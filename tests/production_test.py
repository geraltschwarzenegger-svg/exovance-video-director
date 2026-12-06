"""Integration tests for the agent's edit, scene analysis and restoration commands."""
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

import cv2
import numpy as np
from PIL import Image, ImageDraw

from smoke_test import ROOT, rgb_frame, run, run_script


class VideoProductionTest(unittest.TestCase):
    def make_clips(self, work):
        first, second = work / 'scene 1.mp4', work / 'scene 2.mp4'
        run(
            'ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=red:s=192x108:r=24:d=2',
            '-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=48000:duration=2',
            '-c:v', 'libx264', '-c:a', 'aac', first,
        )
        run(
            'ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=blue:s=160x90:r=30:d=2',
            '-c:v', 'libx264', second,
        )
        return first, second

    def test_timeline_renders_exact_cuts_subtitles_and_mixed_audio(self):
        with TemporaryDirectory(prefix='exovance-edit-test-') as directory:
            work = Path(directory)
            first, second = self.make_clips(work)
            music = work / 'bed.wav'
            run('ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'sine=frequency=880:sample_rate=48000:duration=2', music)
            captions = work / "test's captions.srt"
            captions.write_text('1\n00:00:00,550 --> 00:00:01,100\nExovance\n', encoding='utf-8')
            title_png, overlay = work / 'title.png', work / 'overlay.mov'
            image = Image.new('RGBA', (192, 108))
            ImageDraw.Draw(image).rectangle((9, 9, 27, 24), fill='#ffed29')
            image.save(title_png)
            run(
                'ffmpeg', '-v', 'error', '-loop', '1', '-framerate', '30000/1001', '-i', title_png,
                '-frames:v', '37', '-c:v', 'prores_ks', '-profile:v', '4', '-pix_fmt', 'yuva444p10le', overlay,
            )
            plan = {
                'size': [192, 108], 'fps': '30000/1001',
                'clips': [
                    {'file': first.name, 'start': 0.125, 'end': 0.575, 'gain_db': -4},
                    {'file': second.name, 'start': 0, 'end': 0.8},
                ],
                'music': {'file': music.name, 'start': 0.125, 'gain_db': -9},
                'subtitles': captions.name,
                'overlay': overlay.name,
            }
            source = work / 'edit.json'
            source.write_text(json.dumps(plan), encoding='utf-8')
            checked = json.loads(run_script('edit_timeline.py', source, '--check'))
            self.assertEqual([(c['start_frame'], c['end_frame']) for c in checked['cuts']], [(0, 13), (13, 37)])
            output = work / 'finished edit.mp4'
            result = json.loads(run_script('edit_timeline.py', source, '--output', output))
            self.assertTrue(result['verification']['decoded'])
            self.assertEqual(result['verification']['audio_codecs'], ['aac'])
            self.assertEqual(result['frames'], 37)
            self.assertEqual(result['fps'], '30000/1001')
            def frame(t):
                return np.frombuffer(rgb_frame(output, t), dtype=np.uint8).reshape((108, 192, 3))

            before, after = (frame(t) for t in ('0.39', '0.45'))
            self.assertGreater(before[45, 90, 0], 220)
            self.assertGreater(after[45, 90, 2], 220)
            self.assertGreater(after[15, 15, 0], 200)
            self.assertGreater(after[15, 15, 1], 200)
            self.assertLess(after[15, 15, 2], 90)
            caption_frame = frame('0.8')
            self.assertGreater(np.count_nonzero(caption_frame[52:, :, :2].min(axis=2) > 110), 12)
            self.assertLess(np.count_nonzero(after[52:, :, :2].min(axis=2) > 110), 4)

            raw = run(
                'ffmpeg', '-v', 'error', '-i', output, '-map', '0:a:0', '-ac', '1',
                '-ar', '48000', '-f', 'f32le', '-',
            )
            samples = np.frombuffer(raw, dtype='<f4')
            # The first shot has the dialogue tone plus music. The silent shot retains only music.
            for lo, hi, dialogue in [(4800, 14400, True), (28000, 37600, False)]:
                window = samples[lo:hi]
                values = np.abs(np.fft.rfft(window * np.hanning(len(window))))
                bass, bed = (values[round(f * len(window) / 48000)] for f in (440, 880))
                self.assertGreater(bed, 5)
                if dialogue:
                    self.assertGreater(bass, 20)
                else:
                    self.assertLess(bass, 0.1)

            original = output.read_bytes()
            failure = subprocess.run(
                [sys.executable, str(ROOT / 'scripts/edit_timeline.py'), str(source), '--output', str(output)],
                capture_output=True,
            )
            self.assertNotEqual(failure.returncode, 0)
            self.assertEqual(output.read_bytes(), original)
            plan['clips'][0]['end'] = 5
            source.write_text(json.dumps(plan), encoding='utf-8')
            rejected = work / 'rejected.mp4'
            failure = subprocess.run(
                [sys.executable, str(ROOT / 'scripts/edit_timeline.py'), str(source), '--output', str(rejected)],
                capture_output=True,
            )
            self.assertIn(b'outside the source', failure.stderr)
            self.assertFalse(rejected.exists())

    def test_timeline_preserves_the_full_frame_when_fitting_and_keeps_silent_sources_silent(self):
        with TemporaryDirectory(prefix='exovance-fit-test-') as directory:
            work = Path(directory)
            _, source = self.make_clips(work)
            plan = work / 'portrait.json'
            plan.write_text(json.dumps({
                'size': [90, 160], 'fps': 24, 'clips': [{'file': source.name, 'end': 0.5}],
            }), encoding='utf-8')
            output = work / 'portrait.mp4'
            result = json.loads(run_script('edit_timeline.py', plan, '--output', output))
            self.assertEqual(result['verification']['audio_codecs'], [])
            self.assertEqual(result['frames'], 12)
            frame = np.frombuffer(rgb_frame(output, '0.2'), dtype=np.uint8).reshape((160, 90, 3))
            self.assertLess(frame[10, 45].max(), 10)
            self.assertGreater(frame[80, 5, 2], 220)

    def test_scene_detection_uses_source_time_and_handles_one_scene(self):
        with TemporaryDirectory(prefix='exovance-scenes-test-') as directory:
            work = Path(directory)
            first, second = self.make_clips(work)
            joined = work / 'joined.mp4'
            run(
                'ffmpeg', '-v', 'error', '-i', first, '-i', second, '-filter_complex',
                '[0:v]scale=192:108,fps=24[a];[1:v]scale=192:108,fps=24[b];[a][b]concat=n=2:v=1:a=0',
                '-c:v', 'libx264', '-threads', '2', joined,
            )
            for end, expected in [('3.5', [0.5, 2.0]), ('1.5', [0.5])]:
                result = json.loads(run_script(
                    'media_audit.py', joined, '--out-dir', work / end, '--frames', '2', '--scenes',
                    '--frames-from', '0.5', '--frames-to', end,
                ))
                audit = json.loads(Path(result['audit']).read_text())
                starts = [scene['start_seconds'] for scene in audit['scene_candidates']]
                self.assertEqual(len(starts), len(expected))
                for actual, wanted in zip(starts, expected):
                    self.assertAlmostEqual(actual, wanted, delta=1 / 24)

    def test_sky_repair_and_reviewed_removal_preserve_moving_light_and_audio(self):
        with TemporaryDirectory(prefix='exovance-sky-test-') as directory:
            work = Path(directory)
            width, height, count, rate = 160, 96, 12, 12
            clean_y = np.full((count, height, width), 24, dtype=np.uint8)
            lamp_positions = []
            for n in range(count):
                x = 33 + n * 7
                clean_y[n, 46:51, x:x + 4] = 189
                lamp_positions.append(x)
            marked_y = clean_y.copy()
            marked_y[:, 32:42, 57:61] += 5
            marked_y[:, 32:36, 57:78] += 1
            marked_y[:, 32:42, 78:81] += 5
            neutral = np.full((count, width * height // 2), 128, dtype=np.uint8)
            planes = np.concatenate((marked_y.reshape(count, -1), neutral), axis=1)
            raw = work / 'source.yuv'
            planes.tofile(raw)
            source = work / 'source.mp4'
            run(
                'ffmpeg', '-v', 'error', '-f', 'rawvideo', '-pix_fmt', 'yuv420p', '-s', f'{width}x{height}',
                '-framerate', rate, '-i', raw, '-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=48000:d=1',
                '-c:v', 'libx264', '-qp', '0', '-c:a', 'aac', source,
            )
            plate_dir = work / 'candidate'
            candidate = json.loads(run_script(
                'prepare_sky.py', source, plate_dir, '--roi', '32', '18', '96', '48',
            ))
            self.assertEqual(candidate['status'], 'candidate')
            self.assertEqual(candidate['frames'], count)
            mask = Path(candidate['mask'])
            plate = Path(candidate['plate'])
            prepared = run('ffmpeg', '-v', 'error', '-i', plate, '-pix_fmt', 'yuv420p', '-f', 'rawvideo', '-')
            prepared_y = np.frombuffer(prepared, dtype=np.uint8).reshape(count, -1)[:, :width * height]
            prepared_y = prepared_y.reshape(count, height, width)
            np.testing.assert_array_equal(prepared_y[:, :18], marked_y[:, :18])
            self.assertTrue(np.all(prepared_y[:, 34:41, 58:60] == 24))
            for n, x in enumerate(lamp_positions):
                np.testing.assert_array_equal(prepared_y[n, 46:51, x:x + 4], clean_y[n, 46:51, x:x + 4])

            delivery, review = work / 'delivery.mp4', work / 'review.mkv'
            options = ['--clean-plate', plate, '--mask', mask]
            def reject(*extra):
                rejected = subprocess.run(
                    [str(arg) for arg in (sys.executable, ROOT / 'scripts/replace_text.py', 'remove',
                                          source, delivery, *options, *extra)], capture_output=True,
                )
                self.assertNotEqual(rejected.returncode, 0)
                self.assertFalse(delivery.exists())
                return rejected.stderr

            self.assertIn(b'--reviewed-background', reject())
            self.assertIn(b'unrecognized arguments', reject('--title-overlay', mask))
            run_script('replace_text.py', 'remove', source, review, *options, '--review', '0', '1')
            result = json.loads(run_script(
                'replace_text.py', 'remove', source, delivery, *options, '--reviewed-background', review,
            ))
            self.assertEqual(result['verification']['size'], [width, height])
            self.assertEqual(result['verification']['fps'], str(rate))
            self.assertEqual(result['verification']['audio_streams'], 1)
            self.assertEqual(result['operation'], 'remove')
            def audio_hash(path):
                return run('ffmpeg', '-v', 'error', '-i', path, '-map', '0:a:0', '-c:a', 'copy', '-f', 'hash', '-')
            self.assertEqual(audio_hash(source), audio_hash(delivery))

    def test_align_and_restore_a_shifted_plate(self):
        with TemporaryDirectory(prefix='exovance-align-test-') as directory:
            work = Path(directory)
            clean, marked, aligned, mask, movie, restored = (
                work / name for name in ('clean.png', 'marked.png', 'aligned.png', 'mask.png', 'movie.mp4', 'restored.png')
            )
            size = (240, 160)
            rng = np.random.default_rng(42)
            pixels = np.uint8(rng.integers(30, 200, (size[1], size[0], 3)))
            pixels = cv2.GaussianBlur(pixels, (7, 7), 1.5)
            Image.fromarray(pixels).save(clean)
            transform = np.float32([[1, 0, 3], [0, 1, -2]])
            shifted = cv2.warpAffine(pixels, transform, size)
            marked_image = Image.fromarray(shifted)
            ImageDraw.Draw(marked_image).rectangle((106, 73, 132, 82), fill='white')
            marked_image.save(marked)
            roi = ('100', '65', '40', '25')
            result = json.loads(run_script('replace_text.py', 'align', marked, clean, aligned, '--roi', *roi))
            self.assertAlmostEqual(result['transform'][0][2], 3, delta=0.2)
            self.assertAlmostEqual(result['transform'][1][2], -2, delta=0.2)
            run_script('replace_text.py', 'mask', marked, aligned, mask, '--roi', *roi)
            run(
                'ffmpeg', '-v', 'error', '-loop', '1', '-i', marked,
                '-t', '1', '-c:v', 'libx264', '-crf', '0', '-pix_fmt', 'yuv444p', movie,
            )
            run_script(
                'replace_text.py', 'render', movie, restored, '--clean-plate', aligned,
                '--mask', mask, '--preview-at', '0.5',
            )
            actual = np.asarray(Image.open(restored), dtype=float)
            wrong = np.asarray(marked_image, dtype=float)
            region = np.s_[73:83, 106:133]
            self.assertLess(np.abs(actual[region] - shifted[region]).mean(), 2.5)
            self.assertGreater(np.abs(wrong[region] - shifted[region]).mean(), 80)


if __name__ == '__main__':
    unittest.main()
