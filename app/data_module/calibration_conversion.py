"""Traceable derived unit conversion; never rewrites acquisition records."""
import csv
import json
import math
import os
from pathlib import Path
import shutil
import tempfile
from datetime import datetime, timezone

# Only declared lengths and areas are converted. Volumes require another model.
LENGTH_FIELDS = ('diameter_px', 'projected_diameter_px', 'major_axis_px', 'minor_axis_px',
                 'projected_equivalent_diameter_px', 'projected_major_axis_px', 'projected_minor_axis_px',
                 'length_px', 'width_px', 'perimeter_px', 'mean_projected_diameter_px',
                 'std_projected_diameter_px')
AREA_FIELDS = ('area_px2', 'projected_area_px2')


def convert_rows(rows, snapshot):
    if not snapshot.state.get('is_calibrated'):
        raise ValueError('Conversion requires a confirmed physical scale')
    scale = float(snapshot.state['um_per_pixel'])
    if not math.isfinite(scale) or scale <= 0:
        raise ValueError('Conversion scale must be positive and finite')
    converted = []
    for source in rows:
        row = dict(source)
        available = False
        for field in LENGTH_FIELDS + AREA_FIELDS:
            raw = source.get(field)
            if raw is None or str(raw).strip() == '':
                continue
            value = float(raw)
            if not math.isfinite(value) or value < 0:
                raise ValueError('Invalid pixel measurement: ' + field)
            target = field[:-2] + 'um' if field.endswith('_px') else field[:-3] + 'um2'
            # Always derive from immutable px, including when input has older µm values.
            row[target] = value * scale ** (2 if field in AREA_FIELDS else 1)
            available = True
        if not available:
            raise ValueError('No declared pixel measurement; legacy physical values cannot be reverse-inferred')
        row.update(conversion_calibration_id=snapshot.calibration_id,
                   conversion_um_per_pixel=scale, measurement_unit='um',
                   source_measurement_unit=source.get('source_measurement_unit', source.get('measurement_unit', 'px')))
        for field in ('estimated_volume_um3', 'volume_equivalent_diameter_estimate_um'):
            if field in row:
                row[field] = ''
        if 'estimate_validity' in row:
            row['estimate_validity'] = 'not_applicable'
            row['estimate_reason'] = 'not_recomputed_by_unit_conversion'
        converted.append(row)
    if not converted:
        raise ValueError('No measurement rows to convert')
    return converted


def convert_file(source, destination, snapshot, *, confirmation):
    source, destination = Path(source).resolve(), Path(destination).resolve()
    if not str(confirmation).strip():
        raise ValueError('Confirm that the scale is compatible with this source')
    if destination.exists() or destination == source or source in destination.parents:
        raise ValueError('Choose a new derived output directory')
    with source.open(encoding='utf-8-sig', newline='') as stream:
        rows = list(csv.DictReader(stream))
    converted = convert_rows(rows, snapshot)
    destination.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix='.calibration-', dir=destination.parent))
    try:
        with (stage / 'measurements.csv').open('w', encoding='utf-8-sig', newline='') as stream:
            fields = list(dict.fromkeys(key for row in converted for key in row))
            writer = csv.DictWriter(stream, fieldnames=fields)
            writer.writeheader()
            writer.writerows(converted)
        receipt = dict(schema_version='calibration_conversion_v1', source=str(source),
                       created_at_utc=datetime.now(timezone.utc).isoformat(),
                       source_unchanged=True, rows=len(converted),
                       confirmation=str(confirmation), calibration=snapshot.to_dict(),
                       policy='length_px_times_scale_area_px2_times_scale_squared')
        (stage / 'conversion.json').write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding='utf-8')
        os.rename(stage, destination)
    except Exception:
        shutil.rmtree(stage)
        raise
    return receipt


def convert_batch(jobs, snapshot, *, confirmation, should_stop=lambda: False, report_path=None):
    results = []
    for source, destination in jobs:
        if should_stop():
            results.append(dict(source=str(source), state='not_processed', error='Stopped before this file'))
            continue
        try:
            receipt = convert_file(source, destination, snapshot, confirmation=confirmation)
            results.append(dict(source=str(source), state='passed', receipt=receipt))
        except Exception as exc:
            results.append(dict(source=str(source), state='failed', error=str(exc)))
    if report_path is not None:
        report = Path(report_path)
        if report.exists():
            raise FileExistsError('Choose a new conversion report path')
        report.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix='.conversion-report-', dir=report.parent)
        try:
            with os.fdopen(fd, 'w', encoding='utf8') as stream:
                json.dump(dict(schema_version='calibration_conversion_batch_v1',
                    calibration_id=snapshot.calibration_id, confirmation=confirmation,
                    created_at_utc=datetime.now(timezone.utc).isoformat(), items=results), stream, indent=2)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, report)
        finally:
            Path(temporary).unlink(missing_ok=True)
    return results
