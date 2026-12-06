#!/usr/bin/env python3
"""Prepare a clean-plate candidate for a faint residual watermark on smooth dark sky."""

import argparse
import json
from pathlib import Path
import tempfile

import numpy as np
from PIL import Image, ImageDraw

from file_outputs import require_file
from replace_text import choose_stream, stream_timing
from verify_export import frame_rate, probe, rotation_degrees, run


def interpolate_sky(plane, box, transition, protection, limit, fft):
    x, y, width, height = box
    bounds = np.zeros((height, width), dtype=np.float32)
    bounds[0, :] += plane[y - 1, x:x + width]
    bounds[-1, :] += plane[y + height, x:x + width]
    bounds[:, 0] += plane[y:y + height, x - 1]
    bounds[:, -1] += plane[y:y + height, x + width]
    values = fft.dstn(bounds, type=1, norm='ortho')
    angles_y = np.pi * np.arange(1, height + 1) / (height + 1)
    angles_x = np.pi * np.arange(1, width + 1) / (width + 1)
    eigenvalues = 4 - 2 * np.cos(angles_y[:, None]) - 2 * np.cos(angles_x)
    sky = fft.idstn(values / eigenvalues, type=1, norm='ortho')
    selected = plane[y:y + height, x:x + width]
    correction = np.clip(sky - selected, -limit, limit)
    weight = transition * (1 - protection[y:y + height, x:x + width])
    selected[:] = np.rint(selected + weight * correction).astype(np.uint8)


def edge_weights(width, height, feather):
    y, x = np.indices((height, width), dtype=np.float32)
    distance = np.minimum.reduce([x, y, width - 1 - x, height - 1 - y])
    progress = np.clip(distance / feather, 0, 1)
    return progress * progress * (3 - 2 * progress)


def prepare(args):
    try:
        from scipy import fft, ndimage
    except ImportError as error:
        raise ValueError('Install requirements-analysis.txt to prepare a sky repair.') from error
    source = require_file(args.source)
    output = args.output_dir.resolve()
    if output.exists():
        raise ValueError('Choose a new output directory for the candidate and mask.')
    data = probe(source, strict=True)
    video = choose_stream(data)
    if (video.get('pix_fmt') != 'yuv420p' or video.get('color_range') not in (None, 'unknown', 'tv')
            or video.get('color_transfer') in ('smpte2084', 'arib-std-b67')
            or video.get('color_primaries') == 'bt2020' or rotation_degrees(video) % 360):
        raise ValueError('Use an unrotated, limited-range, 8-bit SDR yuv420p source for sky repair.')
    duration, _, rate = stream_timing(data, video)
    if not duration or not rate or rate != frame_rate(video.get('r_frame_rate')):
        raise ValueError('Sky repair requires a source with a known duration and constant FPS.')
    start = video.get('start_time') or 0
    if abs(float(start) - float(data['format'].get('start_time') or 0)) > 0.0005:
        raise ValueError('Align the video to the source timeline before preparing a moving plate.')

    x, y, width, height = args.roi
    frame_width, frame_height = video['width'], video['height']
    if frame_width % 2 or frame_height % 2:
        raise ValueError('Sky repair requires even source dimensions for yuv420p.')
    if (any(value % 2 for value in args.roi) or min(x, y) < 2 or min(width, height) < 6
            or x + width > frame_width - 2 or y + height > frame_height - 2):
        raise ValueError('The ROI needs even coordinates and dimensions, with two pixels of surrounding image.')
    # Decode extra surrounding pixels to protect lights just beyond the ROI.
    left, top = max(0, x - 12), max(0, y - 12)
    crop_w = min(frame_width, x + width + 12) - left
    crop_h = min(frame_height, y + height + 12) - top
    luma_samples = crop_w * crop_h
    chroma_samples = luma_samples // 4
    frame_bytes = luma_samples + 2 * chroma_samples
    box = (x - left, y - top, width, height)
    chroma_box = tuple(v // 2 for v in box)
    feather = max(1, min(11, width / 4, height / 4))
    weights = edge_weights(width, height, feather)
    chroma_weights = edge_weights(width // 2, height // 2, max(1, feather / 2))
    video_map = f'0:{video["index"]}'
    command = ['ffmpeg', '-nostdin', '-v', 'error', '-xerror']
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.exovance-sky-', dir=output.parent) as temp:
        staging = Path(temp)
        raw, repaired = staging / 'source.yuv', staging / 'sky.yuv'
        run([*command, '-i', str(source), '-map', video_map, '-vf', f'crop={crop_w}:{crop_h}:{left}:{top}',
             '-fps_mode', 'passthrough', '-pix_fmt', 'yuv420p', '-f', 'rawvideo', str(raw)], fail_on_stderr=True)
        frames = 0
        with raw.open('rb') as original, repaired.open('wb') as candidate:
            while chunk := original.read(frame_bytes):
                if len(chunk) != frame_bytes:
                    raise RuntimeError('The decoder produced an incomplete frame.')
                frame = np.frombuffer(bytearray(chunk), dtype=np.uint8)
                y_plane = frame[:luma_samples].reshape(crop_h, crop_w)
                brightness = y_plane.astype(np.float32)
                # The blurred image is used only to compute a protection mask.
                # Output pixels come from the source and the interpolated surface.
                detail = brightness - ndimage.gaussian_filter(brightness, 3.2)
                light = np.maximum(
                    np.clip((detail - 4) / 11, 0, 1) * np.clip((brightness - 34) / 18, 0, 1),
                    np.clip((brightness - 33) / 19, 0, 1),
                )
                protection = ndimage.gaussian_filter(ndimage.maximum_filter(light, size=7), 1.15)
                interpolate_sky(y_plane, box, weights, protection, 6, fft)
                for offset in (luma_samples, luma_samples + chroma_samples):
                    channel = frame[offset:offset + chroma_samples].reshape(crop_h // 2, crop_w // 2)
                    interpolate_sky(channel, chroma_box, chroma_weights, protection[::2, ::2], 4, fft)
                candidate.write(frame)
                frames += 1
        if not frames or abs(frames / float(rate) - duration) > 0.5 / float(rate):
            raise RuntimeError('The decoded frame count does not match the source cadence and duration.')
        deliver = staging / 'candidate'
        deliver.mkdir()
        plate = deliver / 'plate.mkv'
        run([*command, '-filter_complex_threads', '2', '-i', str(source),
             '-f', 'rawvideo', '-pixel_format', 'yuv420p', '-video_size', f'{crop_w}x{crop_h}',
             '-framerate', str(rate), '-i', str(repaired), '-filter_complex',
             f'[{video_map}][1:v:0]overlay=x={left}:y={top}:format=yuv420:shortest=1[plate]',
             '-map', '[plate]', '-fps_mode', 'passthrough', '-c:v', 'ffv1', '-pix_fmt', 'yuv420p',
             str(plate)], fail_on_stderr=True)
        plate_data = probe(plate, strict=True)
        plate_info = choose_stream(plate_data)
        plate_duration, _, plate_rate = stream_timing(plate_data, plate_info)
        if (plate_rate != rate or not plate_duration or abs(plate_duration - duration) > 0.5 / float(rate)
                or (plate_info['width'], plate_info['height']) != (frame_width, frame_height)):
            raise RuntimeError('The prepared plate does not match the source timeline or geometry.')
        mask = Image.new('L', (frame_width, frame_height))
        ImageDraw.Draw(mask).rectangle((x, y, x + width - 1, y + height - 1), fill=255)
        mask.save(deliver / 'mask.png')
        if output.exists():
            raise ValueError('The candidate directory was created while rendering.')
        deliver.rename(output)
    return {'status': 'candidate', 'plate': str(output / 'plate.mkv'), 'mask': str(output / 'mask.png'),
            'roi': args.roi, 'frames': frames}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('output_dir', type=Path, help='New directory for plate.mkv and mask.png.')
    parser.add_argument('--roi', type=int, nargs=4, required=True, metavar=('X', 'Y', 'WIDTH', 'HEIGHT'))
    args = parser.parse_args()
    try:
        result = prepare(args)
    except (OSError, RuntimeError, ValueError) as error:
        parser.exit(1, f'Sky preparation failed: {error}\n')
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
