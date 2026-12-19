"""Repeatable synthetic detector input, plus forced overflow/reset/in-flight events."""
import hashlib, json, time, unittest
from pathlib import Path
from unittest.mock import patch
import cv2
from application_module.production_runtime_service import (
    VisionWorker, get_live_vision_recipe_id, build_runtime_plugin_config,
    build_physical_measurement_runtime_config, Config, ChannelCalibrator)
from hardware_source.synthetic_camera_source import SyntheticFrameSource
from vision_module.core.vision_result import VisionEvent

def detector(total, capacity):
    src = SyntheticFrameSource()
    cal = ChannelCalibrator(real_width_um=300., junction_pos='L')
    cal.auto_calibrate([src._render_frame(i) for i in range(30)])
    assert cal.geometry_ready
    digest = hashlib.sha256()
    frames = iter(range(1, total + 1))
    def next_frame():
        index = next(frames, None)
        if index is None:
            worker._stop_event.set()
            return None
        frame = src._render_frame(index)
        digest.update(frame)
        return frame, index, 100.0 + index/90
    worker = VisionWorker(None, plugin_name=get_live_vision_recipe_id(),
        plugin_config=build_runtime_plugin_config(junction_pos="L", plugin_config={
            "confirmed_analysis_roi": dict(rect=[339,0,665,768], frame_shape=[768,1024],
                                          generation_direction="L",source_id="fixed:synthetic::0"),
            "physical_measurement": build_physical_measurement_runtime_config(Config, 100.0)}),
        plugin_runtime_mode="live", calibrator=cal, frame_getter=next_frame, max_event_buffer=capacity)
    return worker, digest

class Replay(unittest.TestCase):
    def setUp(self):
        old = cv2.getNumThreads()
        cv2.setNumThreads(4)
        self.addCleanup(cv2.setNumThreads,old)

    def test_same_input(self):
        count = 540
        w, digest = detector(count,1000)
        self.addCleanup(w.stop)
        start = time.perf_counter()
        w._run_loop()
        dt = time.perf_counter()-start
        status = w.get_status()
        self.assertEqual(status['processed_frame_count'],count,status.get('last_error'))
        self.assertEqual(status['discarded_event_count'],0)
        self.assertEqual(status['frame_gap_count'],0)
        events = [[e.frame_id,e.timestamp,e.droplet.id,e.droplet.diameter_px,e.droplet.diameter_um,
                   e.droplet.projected_area_px2] for e in w.get_new_events()
                  if e.event_type=='new_droplet_detected']
        self.assertGreater(len(events),0)
        data = dict(frames=count, sha256=digest.hexdigest(), events=events)
        Path('replay.json').write_text(json.dumps(data,indent=2),encoding='utf8')
        print('replay fps',count/dt, 'events',len(events), 'sha256',data['sha256'])
        frozen = Path(__file__).with_name('reference.json')
        self.assertTrue(frozen.is_file(), 'Missing synthetic replay reference')
        self.assertEqual(data,json.loads(frozen.read_text(encoding='utf8')))

    def test_event_loss_reasons(self):
        w, _ = detector(3,1)
        self.addCleanup(w.stop)
        analyze = w.plugin.analyze_frame
        def emit(*args, **kw):
            result=analyze(*args, **kw)
            result.events=[VisionEvent('bad_frame',kw['timestamp'],kw['frame_id'])]
            if kw['frame_id']==3:
                w.set_analysis_enabled(False)
                w.set_analysis_enabled(True)
            return result
        with patch.object(w.plugin, 'analyze_frame', side_effect=emit):
            w._run_loop()
        self.assertEqual(w.get_new_events(),[])
        status=w.get_status()
        self.assertEqual(status['discarded_event_count'],3,status.get('last_error'))
        if 'discarded_events_by_reason' in status:
            self.assertEqual(status['discarded_events_by_reason'],dict(reset=1,overflow=1,stale_generation=1))
        if "generated_events" in status:
            self.assertEqual(status["generated_events"], 3)
            self.assertEqual(status["dequeued_events"] + status["preview_events"] +
                status["pending_event_count"] + status["discarded_event_count"], 3)
