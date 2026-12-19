import argparse, csv, hashlib, json, os, runpy, shutil, sys, time, traceback
from pathlib import Path
from types import SimpleNamespace
from statistics import median
def csv_read(f):
    with f.open(encoding="utf-8-sig") as s:return list(csv.DictReader(s))
def check_records(records, d, r):
    assert d["verified"] and not d["errors"] and len(d["cycles"])==r["cycles"]
    for m in d['metrics']:
        assert m["discarded"]==0 and m['detect']>0
    receipt_files=list(records.rglob('run_terminal_receipt*.json'))
    assert len(receipt_files)>=r["cycles"]
    for f in receipt_files:
        release=json.loads(f.read_text(encoding='utf-8-sig'))['resource_release']
        assert release["state"]=="confirmed" and not release["pending_resources"] and not release["errors"]
    if not d["fixed"]:return
    indices=csv_read(records/'dataset_index_v2.csv')
    txns=[json.loads(f.read_text(encoding='utf8')) for f in records.rglob('POINT_TXN*.json')]
    assert len(indices)==len(txns)==len(set(row['point_id'] for row in indices))==r["cycles"]
    assert {row['point_id'] for row in indices}=={t['point_id'] for t in txns}
    for txn in txns:
        assert [s["stage"] for s in txn["history"]]==["PREPARED","EVIDENCE_COMMITTED","INDEX_COMMITTED","COMMITTED"]
    for row in indices:
        folder=next(records.rglob(row['point_id']))
        droplets=csv_read(next(folder.glob('*_droplets.csv')))
        pressure=csv_read(records/droplets[0]["pressure_trace_ref"])
        lookup={x["pressure_sample_id"]:x for x in pressure}
        assert len(pressure)==len(lookup)
        for drop in droplets:
            sample=lookup[drop["pressure_sample_id"]]
            assert sample["pressure_sample_valid"]=="TRUE"
            assert sample["run_id"]==drop["run_id"]==row["run_id"]
            stamp=int(drop["timestamp_monotonic_ns"])
            assert int(sample["timestamp_monotonic_ns"])<=stamp
            assert int(drop["pressure_window_end_monotonic_ns"])<=stamp
            assert drop['point_id']==row['point_id']
        if r["mode"] in ("dual","raw"):
            pairs=csv_read(next(folder.rglob("*RAW*.frames.csv")))
            source={x["source_frame_id"]:x["timestamp_monotonic_ns"] for x in pairs}
            assert len(source)==len(pairs)
            assert all(source[x["frame_id"]]==x["timestamp_monotonic_ns"] for x in droplets)
    return d.get('source_sha256')

def sample_result(out):
    from hardware_source.synthetic_camera_source import SyntheticFrameSource
    from offline_main import process_video
    import cv2
    cv2.setNumThreads(4)
    src = SyntheticFrameSource()
    video = out / "channel.avi"
    w = cv2.VideoWriter(str(video), cv2.VideoWriter_fourcc(*"MJPG"), 90.0,
                        (src.width, src.height), False)
    try:
        assert w.isOpened()
        for i in range(360):
            w.write(src._render_frame(i))
    finally:
        w.release()
    cap = cv2.VideoCapture(str(video))
    try:
        assert cap.isOpened() and sum(1 for _ in iter(lambda: cap.read()[0], False)) == 360
    finally:
        cap.release()
    results = []
    for repeat in range(2):
        folder = out/f"analysis{repeat}"
        folder.mkdir()
        row = process_video(str(video), output_dir=str(folder), real_width=300., junction_pos="L",
                            show_window=False, enable_state_selector=False, write_ui_video=False,
                            opencv_threads=4)
        assert row["termination_reason"] == "natural_eof" and row["bad_frame_count"] == 0, str(row)[:800]
        assert row["total_droplets"] > 0 and Path(row["micro_csv_path"]).is_file(), str(row)[:800]
        results.append({k:row[k] for k in ("status","execution_mode","plugin_name_resolved","total_droplets",
                                               "mean_dia_um","std_dia_um","bad_frame_count","termination_reason")})
    assert results[0] == results[1], results
    return {"frames":360,"input_sha256":hashlib.sha256(video.read_bytes()).hexdigest(),"analysis":results}



def drive(product,out,duration,stream,sequence,faults):
    args=SimpleNamespace(before=False, cycles=1, fixed=True, seconds=duration, streams=stream,
                         demo=True, sequence=sequence, screens=False, label=False, faults=faults,
                         assembly=False, terminal=False, emergency=False, switch=False)
    run=SimpleNamespace(report=out)
    from PySide6 import QtCore, QtWidgets, QtTest, QtGui
    import psutil
    import cv2
    import numpy as np
    from application_module import production_runtime_host as hosts, composition_root
    from hardware_source.synthetic_camera_source import SyntheticFrameSource
    cv2.setNumThreads(4)
    camera_factory, pump_factory = hosts.create_camera_source, hosts.create_live_pump_controller
    def camera(sel):
        assert sel.adapter_id == "synthetic"
        src = camera_factory(sel)
        assert isinstance(src, SyntheticFrameSource)
        return src
    def pump(config, *, adapter_selection):
        assert adapter_selection.adapter_id == "simulated_pressure"
        return pump_factory(config, adapter_selection=adapter_selection)
    hosts.create_camera_source, hosts.create_live_pump_controller = camera, pump
    clock = time.perf_counter
    result = {"before": args.before, "cycles": [], "errors": [], "events": []}
    def log(*values):
        print(*values, flush=True)
        result["events"].append([round(clock()-started,3), *map(str, values)])
    def failure(kind, value, tb):
        detail = "".join(traceback.format_exception(kind, value, tb))
        print(detail, flush=True)
        result["errors"].append(detail)
        QtCore.QCoreApplication.exit(1)
    sys.excepthook = failure
    def click(widget):
        for parent in parents(widget):
            if isinstance(parent, QtWidgets.QScrollArea):
                parent.ensureWidgetVisible(widget)
        assert widget.isEnabled() and widget.isVisible(), (widget.text(), widget.toolTip(), widget.isVisible(), widget.isEnabled())
        pos=QtCore.QPoint(8,widget.height()//2) if isinstance(widget,QtWidgets.QCheckBox) else widget.rect().center()
        QtTest.QTest.mouseClick(widget, QtCore.Qt.MouseButton.LeftButton,pos=pos)
    def parents(w):
        while w.parentWidget():
            w = w.parentWidget()
            yield w
    def choose(combo, key):
        index = combo.findData(key)
        assert index >= 0, key
        combo.setCurrentIndex(index)
    def accept(dialog):
        def yes():
            box = QtWidgets.QApplication.activeModalWidget()
            assert isinstance(box, QtWidgets.QMessageBox) and (box.objectName()==dialog if dialog else box.windowTitle()=="Exit Dataset Builder"), str(box)
            click(box.button(QtWidgets.QMessageBox.StandardButton.Yes))
        QtCore.QTimer.singleShot(60,yes)
    def until(check, detail, limit=6):
        deadline=clock()+limit
        while not check():
            if clock() > deadline:
                raise AssertionError(str(detail()))
            yield 50
    def workflow(front):
        window, host = front.shell, front.runtime_host
        window.resize(1440,900)
        page = window.prepare_page
        live = window.run_page
        dock = host.live_operation_dock
        console = live.console
        def snap(name):
            if args.screens: assert window.grab().save(str(out/(name+".png")))
        for i in range(args.cycles):
            window.select_route("prepare")
            yield 200
            if args.demo:
                assert Path(page.output_root.text()) == out/"profile/simulation/records"
                assert page.generation_direction.currentData()=="L"
            page.output_root.setText(str(out/"records"))
            if args.demo:
                assert Path(page.template_path.text()) == product/"app/examples/db_simulation.json"
                assert page.camera_adapter.adapter.currentData() == "synthetic"
                assert page.pressure_adapter.adapter.currentData() == "simulated_pressure"
                assert not page.camera_adapter.adapter.isEnabled()
            page.advanced_toggle.setChecked(True)
            choose(page.generation_direction,"L")
            choose(page.camera_adapter.adapter,"synthetic")
            choose(page.pressure_adapter.adapter,"simulated_pressure")
            yield 150
            if args.faults and not i:
                from unittest.mock import patch, Mock
                with patch.object(hosts, "create_camera_source",side_effect=ValueError("camera unavailable")), \
                        patch.object(hosts,"create_live_pump_controller") as never:
                    click(page.discover_hardware)
                    never.assert_not_called()
                    assert "NOT ATTEMPTED" in page.pressure_adapter.connection_status.text()
                fake=Mock()
                fake.describe_device.side_effect=ValueError("bad pressure descriptor")
                fake.emergency_stop_all.side_effect=[OSError("busy"),OSError("busy again"),None]
                with patch.object(hosts,"create_live_pump_controller",return_value=fake) as factory:
                    click(page.discover_hardware)
                    yield 150
                    log("retained",page.discovery_status.text(),host.occupancy_reason())
                    snap("cleanup")
                    assert not host.camera_source and host.pressure_controller is fake
                    assert fake.emergency_stop_all.call_count==1 and not page.discover_hardware.isEnabled()
                    assert "Cleanup pending" in host.occupancy_reason()
                    click(page.cleanup_retry)
                    assert fake.emergency_stop_all.call_count==2 and "busy again" in page.discovery_status.text()
                    click(page.cleanup_retry)
                    assert not host.pressure_controller and not host.occupancy_reason()
                    fake.close.assert_called_once()
                    assert factory.call_count==1
            click(page.discover_hardware)
            log(page.discovery_status.text())
            panel = page.channel_alignment
            yield from until(lambda: host.frame_hub and not panel.canvas.image.isNull() and panel.source_id.startswith(host._preview_session_id), lambda: page.discovery_status.text())
            if args.faults:
                src=host.camera_source
                click(page.discover_hardware)
                assert src is host.camera_source
            click(panel.confirm_button)
            for j,combo in enumerate(page._mapping_combos.values()): combo.setCurrentIndex(combo.findData(("oil","water")[j^(i%2 if args.faults else 0)]) if j < 2 else 0)
            for box in page.checkboxes.values(): box.setChecked(True)
            click(page.review_button)
            yield 100
            snap("prepare")
            log(page.result.toPlainText()[:600])
            if args.faults and not i:
                from runtime_module.prepare_configuration import PrepareReceipt
                with patch.object(PrepareReceipt,"save_bundle",side_effect=OSError("disk full")):
                    accept("prepareLiveAssemblyConfirm")
                    click(page.confirm_button)
                    assert "disk full" in page.result.toPlainText()
                    assert not front.session.confirmed_for_this_run and not host.production_service.assembled
            if args.assembly and not i:
                from unittest.mock import patch
                failed=host.production_service
                with patch.object(failed,"_assemble",side_effect=RuntimeError("assembly injection")):
                    accept("prepareLiveAssemblyConfirm")
                    click(page.confirm_button)
                yield 200
                log("failed assembly",failed.closed,host.storage_guard.session_owned,host.storage_guard.pending)
                assert failed.closed and not host.storage_guard.session_owned and not host.storage_guard.pending
                assert not host.camera_source and not host.pressure_controller and not front.operation_coordinator.current()
                assert not front.session.confirmed_for_this_run
                click(page.discover_hardware)
                yield from until(lambda:host.frame_hub and not panel.canvas.image.isNull(),lambda:page.discovery_status.text())
                click(panel.confirm_button)
                for j,combo in enumerate(page._mapping_combos.values()): combo.setCurrentIndex(combo.findData(("oil","water")[j]) if j<2 else 0)
                click(page.review_button)
                yield 150
            accept("prepareLiveAssemblyConfirm")
            click(page.confirm_button)
            s = host.production_service
            assert s.assembled, page.result.toPlainText()
            if args.faults:
                assert host.engineering_session.provider.channel_mapping == dict(front.session.draft.physical_channels)
                log("binding", host.engineering_session.provider.channel_mapping)
            log("assembled",s.flow.auto_state)
            window.select_route("run")
            yield 600
            snap("live")
            strip = live.observation_strip
            if not strip.calibration_button.isVisible(): click(dock.handles["calibration"])
            yield 200
            click(strip.calibration_button)
            yield from until(lambda: strip.calibration_confirm.isEnabled(),lambda: (s.flow.status_message,console.feedback.text(),strip.calibration_state.text()),12)
            click(strip.calibration_confirm)
            yield 450
            log("calibration",s.flow.auto_state,strip.calibration_state.text(),console.feedback.text())
            if not console.capture.isVisible(): click(dock.left_handles["observe"])
            yield 180
            snap("capture")
            if args.label:
                combo=console.generation_choice
                assert combo.currentIndex()==-1 and not combo.currentText(), combo.currentText()
                assert 'manual point' in dock.help.text().lower(), dock.help.text()
            if args.demo and args.seconds==10 and args.streams=="dual":
                assert args.fixed and args.streams=="dual" and args.seconds == s.flow.simulation_point_seconds
                result["native_simulation_point_seconds"] = args.seconds
            elif args.fixed:
                # Isolated input: select duration/stream policy at the production capture boundary.
                original = s.flow.start_steady_gated_capture
                def timed_point(*a, **kw):
                    kw["point_metadata"]=dict(kw.get("point_metadata") or {},
                        condition_completion_policy="fixed_duration",condition_duration_sec=args.seconds,
                        recording_streams={"ui":args.streams in ("dual","ui"),"raw":args.streams in ("dual","raw")})
                    return original(*a,**kw)
                s.flow.start_steady_gated_capture=timed_point
            proc=psutil.Process()
            def resources(): return [proc.memory_info().rss,proc.num_threads(),proc.num_handles()]
            times=[]
            dispatched=clock()
            click(console.capture)
            yield from until(lambda: s.flow.recording_expected_active or (args.streams=="none" and s.flow.auto_state!=5),
                             lambda:(console.feedback.text(),s.flow.status_message),5)
            log("recording",s.flow.auto_state)
            if args.label:
                yield from until(combo.isEnabled,lambda:combo.toolTip())
                click(combo)
                yield 150
                item=combo.findData("positive_sample_sphere")
                assert item>=0
                view=combo.view()
                idx=combo.model().index(item,0)
                view.scrollTo(idx)
                yield 420
                assert view.isVisible()
                QtTest.QTest.mouseMove(view.viewport(),view.visualRect(idx).center())
                yield 100
                QtTest.QTest.mouseClick(view.viewport(),QtCore.Qt.MouseButton.LeftButton,pos=view.visualRect(idx).center())
                log("combo",combo.currentIndex(),combo.currentText(),view.isVisible())
                yield from until(console.generation_confirm.isEnabled,lambda:(combo.currentText(),console.feedback.text()))
                click(console.generation_confirm)
                yield 300
                log("label",s.flow.get_generation_state_view_model().get("selected_state_id"),console.feedback.text())

            rates={"click_to_record_ms":round((clock()-dispatched)*1000,2)}
            result.setdefault("metrics",[]).append(rates)
            def stats():
                v=s.vision_worker.get_status()
                return np.array([host.frame_hub.get_info()["framehub_total_frames"],v["processed_frame_count"],
                    s._frame_consumer.snapshot()["new_frame_count"],window.presentation_health()["painted_image_count"],
                    v["frame_gap_count"],v["discarded_event_count"],s.flow.total_droplets],dtype=float)
            yield 3000 if args.seconds>4 else 500
            rates["resources_start"]=resources()
            begin=stats()
            now=clock()
            startcpu=time.process_time()
            limit=now+max(0.5,args.seconds-(3 if not args.fixed else 0))
            last_log=now
            while clock()<limit:
                if clock()-last_log>60:
                    last_log=clock()
                    log("checkpoint",round(last_log-now),resources(),(stats()-begin).tolist())
                if args.switch:
                    route=("run","prepare","diagnostics_maintenance","run")[int(clock()-now)%4]
                    if route!=locals().get("previous_route"):
                        window.select_route(route)
                        previous_route=route
                if args.fixed and not args.before and "timed_display" not in rates:
                    measurement = window.snapshot.payload["vision"]["measurement"]
                    if measurement.get("running") and measurement.get("recent_count", 0) > 0:
                        rates["timed_display"] = {k:measurement.get(k) for k in
                            ("before_count","timed_count","recent_count","recent_sec","frequency_hz")}
                times.append(clock())
                yield 20
            if args.switch:
                window.select_route("run")
                yield 200
            rates["resources_end"]=resources()
            diff=stats()-begin
            v = s.vision_worker.get_status()
            rates["event_discards"] = v.get("discarded_events_by_reason")
            assert not v.get("exception_count") and not v.get("last_error") and diff[1]>0 and diff[5]==0, v
            if args.seconds>=10: assert diff[6]>0, diff
            duration=clock()-now
            rates.update(dict(zip(("acq","detect","main","paint"),(diff[:4]/duration).round(3).tolist())))
            rates.update(seconds=duration,cpu=(time.process_time()-startcpu)/duration,gaps=diff[4],discarded=diff[5],drops=diff[6],
                         response_ms=np.percentile(np.diff(times)*1000,[50,95,99,100]).tolist(),timing=s.runtime_timing_snapshot())
            if args.fixed:
                yield from until(lambda: s.flow.auto_state not in (6,7,8) and not s.recorder_ui.is_recording and not s.recorder_raw.is_recording,lambda:(s.flow.auto_state,s.flow.status_message,s.flow.condition_timer.snapshot()),15)
            log("status",s.flow.status_message,s.recorder_ui.is_recording,s.recorder_raw.is_recording, rates["detect"], rates["main"],rates["drops"])
            snap("recorded")
            if args.emergency:
                assert not args.fixed
                if not dock.stop_confirm.isVisible():
                    click(dock.corner_handle)
                    yield 200
                click(dock.stop_confirm)
                yield from until(lambda:dock.stop.isVisible() and dock.stop_confirm.isEnabled(),lambda:dock.stop_note.text())
                assert not s.flow.emergency_stop_reason_pending and s.flow.recording_expected_active
                click(dock.stop_confirm)
                yield from until(console.emergency_reason_dialog.isVisible,lambda:(console.feedback.text(),dock.stop_note.text()))
                console.emergency_reason_dialog.close()
                yield 250
                assert s.flow.emergency_stop_reason_pending
                assert console.end_live_session.property("endPhase")=="stop_tail" and not console.end_live_session.isEnabled()
                snap("reopen_reason")
                click(console.emergency_reason_button)
                choose(console.emergency_reason_choice,"CUSTOM")
                click(console.emergency_reason_submit)
                assert s.flow.emergency_stop_reason_pending
                console.emergency_reason_note.setText("Synthetic UI regression")
                click(console.emergency_reason_submit)
                yield from until(lambda:not s.flow.emergency_stop_reason_pending,lambda:console.emergency_reason_status.text())
                log("reason_saved",s.flow.auto_state)
                yield from until(lambda:console.end_live_session.isEnabled() and not s.flow.control_stop_context,
                                 lambda:(console.feedback.text(),s.flow.control_stop_context),10)
            if args.sequence:
                if not console.start_auto.isVisible(): click(dock.left_handles["setup"])
                yield 450
                def detail():
                    info=s.flow.get_pressure_sequence_status()
                    return (console.start_auto.toolTip(),console.confirm_step.toolTip(),s.flow.auto_state,
                        s.flow.status_message,console.feedback.text(),str(info.get("steps"))[:400])
                log("plan",*detail())
                click(console.start_auto)
                yield from until(lambda:console.confirm_step.isEnabled() and console.confirm_step.isVisible(),detail)
                click(console.confirm_step)
                yield 600
                yield from until(lambda:any(x.get("status")=="done" for x in s.flow.get_pressure_sequence_status().get("steps",[])),detail,24)
                result["template_complete"] = True
                log("template_done",*detail())
            end_started=clock()
            if not console.end_live_session.isVisible(): click(dock.handles["end"])
            yield 100
            accept("endLiveSessionConfirm")
            click(console.end_live_session)
            yield from until(lambda:s.end_phase=="observing" and console.end_live_session.isEnabled() and console.end_live_session.property("endPhase")=="observing",lambda:(s.end_phase,s.end_error,console.feedback.text()),12)
            snap("observation")
            if args.terminal:
                from unittest.mock import patch
                failing = patch.object(s.cleanup_guard,"finalize_terminal_receipt",side_effect=OSError("receipt full"))
                failing.start()
            accept("endLiveSessionConfirm")
            click(console.end_live_session)
            yield from until(lambda: host.production_service is not s,lambda:(s.end_phase,s.end_error,console.feedback.text()))
            assert front.operation_coordinator.current() is None and not host.camera_source and s.closed
            if args.faults:
                assert not panel.confirmed and panel.canvas.image.isNull()
            rates["end_seconds"]=clock()-end_started
            if args.terminal:
                assert host.storage_guard.pending and host.storage_retained_service is s
                assert window.snapshot.payload["evidence"]["terminal_state"]=="storage_fault"
                window.select_route("settings")
                window.settings_page.settings_sections.setCurrentWidget(host.storage_panel)
                yield 300
                click(host.storage_panel.reviewed)
                yield 100
                click(host.storage_panel.retry)
                yield 200
                assert host.storage_guard.pending and host.storage_retained_service is s
                assert s._end_recording_finalized
                log("receipt_retry_failed_recording_finalized",s._end_recording_finalized)
                failing.stop()
                click(host.storage_panel.retry)
                yield 200
                assert not host.storage_guard.pending and host.storage_retained_service is None
                evidence=window.snapshot.payload["evidence"]
                assert evidence.get("terminal_receipt_path") and Path(evidence["terminal_receipt_path"]).exists(), evidence
                log("terminal_recovered",evidence["terminal_state"])
            rates["released"]=resources()
            result["cycles"].append(i+1)
            log("released",i+1)
        yield 250
        accept("")
        window.close()
    show = composition_root.FrontendApplication.show
    def observed(front):
        show(front)
        steps=workflow(front)
        def run():
            try:
                delay=next(steps)
            except StopIteration:
                return
            except BaseException:
                failure(*sys.exc_info())
                return
            QtCore.QTimer.singleShot(delay,run)
        QtCore.QTimer.singleShot(600,run)
        QtCore.QTimer.singleShot(int(1000*(40+args.cycles*(args.seconds+45))),lambda:QtCore.QCoreApplication.exit(3))
    composition_root.FrontendApplication.show=observed
    sys.argv=[str(product/"main.py"),"--settings-root",str(out/"profile")]
    if args.demo:
        sys.argv.append("--demo")
    # Qt's Windows offscreen backend has no font database on some hosts.
    # Load the installed fonts for this process only, before creating any widgets.
    app=QtWidgets.QApplication.instance() or QtWidgets.QApplication([sys.argv[0]])
    result["fonts"]=[]
    if sys.platform=="win32":
        for font in ("segoeui.ttf","segoeuib.ttf","consola.ttf","consolab.ttf","seguisym.ttf"):
            path=Path(os.environ["WINDIR"])/"Fonts"/font
            if path.is_file() and QtGui.QFontDatabase.addApplicationFont(str(path))>=0:
                result["fonts"].append(font)

        app.setFont(QtGui.QFont("Segoe UI",10))
    result["dpr"]=app.primaryScreen().devicePixelRatio()
    result["source_sha256"]={p.relative_to(product).as_posix():hashlib.sha256(p.read_bytes()).hexdigest()
                             for p in sorted(product.rglob("*.py*")) if p.suffix in (".py",".pyw")}
    started=clock()
    try:
        runpy.run_path(sys.argv[0],run_name="__main__")
    except SystemExit as ex:
        result["exit"]=ex.code
    finally:
        (run.report/"result.json").write_text(json.dumps(result,indent=2),encoding="utf8")
    assert result["exit"]==0 and len(result["cycles"])==args.cycles and not result["errors"]
    for meta in (out/"records").rglob("*.metadata.json"):
        d=json.loads(meta.read_text(encoding="utf8"))
        w=d["async_writer_status"]
        video=meta.parent/d["filename"]
        assert not w.get("presentation_gap")
        assert w["stopped_cleanly"] and not w["worker_alive"]
        assert not any(w[k] for k in ("dropped_count","aborted_count","rejected_size_count","error_count","timeline_error_count","observer_error_count","cleanup_error_count"))
        cap=cv2.VideoCapture(str(video))
        assert cap.isOpened() and abs(cap.get(cv2.CAP_PROP_FPS)-d["container_fps"])<0.001
        count=0
        while True:
            ok,frame=cap.read()
            if not ok: break
            assert list(frame.shape[:2][::-1])==d["frame_size"]
            count+=1
        cap.release()
        with video.with_suffix(".frames.csv").open(encoding="utf-8-sig") as stream:
            rows=list(csv.DictReader(stream))
        assert count==w["written_count"]==len(rows)>0
        ids=[int(row["source_frame_id"]) for row in rows]
        ns=[int(row["timestamp_monotonic_ns"]) for row in rows]
        assert ids==sorted(ids) and ns==sorted(ns)
        assert all(int(row["video_frame_index"])==i and abs(float(row["video_time_sec"])-i/w["fps"])<1e-6 for i,row in enumerate(rows))
        wall=w["presentation_stop_monotonic"]-w["presentation_origin_monotonic"]
        if w["presentation_clock"]: assert abs(count/w["fps"]-wall)<0.1
        else: assert ids[-1]-ids[0]+1==count==len(set(ids))
        result.setdefault("videos",[]).append(dict(name=video.name,n=count,unique=len(set(ids)),fps=len(set(ids))/wall,
            source_fps=(len(set(ids))-1)*1e9/(ns[-1]-ns[0]) if ns[-1]>ns[0] else None,
            repeat=1-len(set(ids))/count,fill=w["presentation_repeat_count"],queue=w["queue_high_water"]))
    assert len(result.get("videos",[]))==args.cycles*{"none":0,"ui":1,"raw":1,"dual":2}[args.streams]
    if args.fixed:
        def read_csv(file):
            with file.open(encoding="utf-8-sig") as stream: return list(csv.DictReader(stream))
        records = out/"records"
        legacy, current = [read_csv(records/name) for name in ("dataset_index.csv","dataset_index_v2.csv")]
        assert len(legacy)==len(current)==args.cycles
        result["points"]=[]
        for item in current:
            assert item["record_status"]=="fixed_duration_complete"
            if args.label:
                log("label_record",item["manual_droplet_generation_state_label"],item["measurement_availability"])
                assert item["manual_droplet_generation_state_label"]=="positive_sample_sphere",item
                assert item["measurement_availability"]=="available",item
            directory=next(records.rglob(item["point_id"]))
            rows=read_csv(next(directory.glob("*_droplets.csv")))
            old=read_csv(directory/(item["seq_id"]+".csv"))
            trans=[json.loads(line) for line in (directory/"transition_observations.jsonl").read_text(encoding="utf8").splitlines()]
            assert len(rows)==len(old)==len(trans)>0
            assert [int(r["droplet_id"]) for r in rows]==[int(r["droplet_id"]) for r in trans]
            assert len({r["droplet_id"] for r in rows})==len(rows) and all(int(r["droplet_id"])>0 for r in rows)
            assert all(int(a["timestamp_monotonic_ns"])<=int(b["timestamp_monotonic_ns"]) for a,b in zip(rows,rows[1:]))
            if args.streams in ("dual","raw"):
                timeline = {r["source_frame_id"]: r["timestamp_monotonic_ns"]
                            for r in read_csv(next(directory.rglob("*RAW*.frames.csv")))}
                assert all(timeline.get(r["frame_id"]) == r["timestamp_monotonic_ns"] for r in rows)
            assert all(r["pressure_sample_id"] and r["pressure_window_valid"]=="TRUE" for r in rows)
            result["points"].append(len(rows))
        stages=[json.loads(p.read_text(encoding="utf8"))["stage"] for p in records.rglob("POINT_TXN*.json")]
        assert stages==["COMMITTED"]*args.cycles, stages
        assert sum(result["points"])==sum(int(row["total_droplets"]) for row in legacy)
    result.update(verified=True, streams=args.streams, fixed=args.fixed)
    check_records(out/"records", result, {"mode":args.streams, "cycles":args.cycles})
    if args.demo:
        points = list((out/"records").rglob("point_metadata.json"))
        assert points and all('"db_demo"' in p.read_text(encoding="utf-8-sig") for p in points)
        result["simulation_marked"] = True
    result["record_check"] = "passed"
    if not args.before:
        samples = []
        for trace in (out/("profile/simulation" if args.demo else "profile")/"run_records/sessions").glob("*/events.jsonl"):
            with trace.open(encoding="utf-8-sig") as stream:
                for line in stream:
                    event = json.loads(line)
                    if event.get("event") != "health_sample":
                        continue
                    status = event["payload"]["status"]
                    context, v = status["main"]["context"], status["vision"]
                    samples.append((context.get("rss_bytes"), context.get("handle_count"),
                        v.get("generated_events"), v.get("preview_events"), v.get("dequeued_events"),
                        v.get("pending_event_count"), v.get("discarded_event_count"),
                        v.get("discarded_events_by_reason",{}).get("overflow"),
                        v.get("lifetime_processed_frames"), status["acquisition"].get("total_frames")))
        if samples and all(all(isinstance(x,int) for x in row) for row in samples):
            result["monitor"] = dict(samples=len(samples),
                unbalanced=sum(int(row[2]!=sum(row[3:7])) for row in samples),
                overflow=max(row[7] for row in samples),
                counts_at_last_sample=dict(zip(("generated","preview","dequeued","pending","discarded",
                    "overflow","processed","acquired"),samples[-1][2:])))
            for k,key in enumerate(("rss_bytes","handles")):
                vals = [r[k] for r in samples]
                result["monitor"][key] = dict(first=vals[0],last=vals[-1],peak=max(vals),
                    medians=[float(np.median(x)) for x in np.array_split(vals,min(4,len(vals)))])

    return {k:v for k,v in result.items() if k not in ('source_sha256','events','fonts')}
