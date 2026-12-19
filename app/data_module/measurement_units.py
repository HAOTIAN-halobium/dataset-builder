"""Keep pixel statistics out of physical columns at the persistence boundary."""
def pixel_event(droplet):
    return (droplet is not None and bool(getattr(droplet, 'pixel_measurement_valid', False))
            and getattr(droplet, 'channel_valid', None) is True
            and getattr(droplet, 'diameter_um', None) is None
            and getattr(droplet, 'diameter_px', None) is not None)


def event_value(droplet):
    return droplet.diameter_px if pixel_event(droplet) else droplet.diameter_um


def pixel_summary(summary):
    result = dict(summary or {})
    for field in ('mean_projected_diameter_um', 'std_projected_diameter_um'):
        if field in result:
            result[field[:-2] + 'px'] = result[field]
            result[field] = ''
    result.update(measurement_unit='px', physical_scale_available=False)
    return result


def micro_rows(header, rows, unit):
    if unit != 'px':
        return header, rows
    result = []
    for row in rows:
        values = list(row)
        value = values[2]
        values[2] = ''
        result.append(values + [value, 'px'])
    return list(header) + ['diameter_px', 'measurement_unit'], result


def blank_physical_index(header, row):
    values = list(row)
    for field in ('mean_dia_um', 'std_dia_um', 'um_per_pixel'):
        if field in header:
            values[header.index(field)] = ''
    return values
