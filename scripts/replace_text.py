#!/usr/bin/env python3
"""Restore a masked title from a clean plate, then optionally composite a new title."""
import argparse
import hashlib
import json
import math
from pathlib import Path
import tempfile

import numpy as np
from PIL import Image, ImageColor, ImageDraw, ImageFilter, ImageFont

from delivery_profile import expected_fps, mp4_audio_options, parse_fps, target_fps
from export_size import RESOLUTIONS, delivery_size
from file_outputs import distinct_output, finish, require_file
from media_formats import check_alpha_sdr, check_sdr
from verify_export import duration_seconds, frame_rate, probe, rotation_degrees, run, verify_export, video_streams


def png_pixels(path, mode):
    with Image.open(path) as image:
        if image.format != 'PNG' or getattr(image, 'n_frames', 1) != 1:
            raise ValueError(f'Expected a single PNG frame: {path.name}.')
        if image.mode.startswith('I') or image.mode == 'F':
            raise ValueError(f'Expected an 8-bit PNG: {path.name}.')
        return image.convert(mode)


def make_title(args):
    font_path = require_file(args.font)
    output = distinct_output(args.output, (font_path,), args.overwrite)
    if output.suffix.lower() != '.png':
        raise ValueError('Save the title as a transparent PNG.')
    if min(args.size) <= 0 or args.font_size <= 0 or args.stroke < 0 or not args.text.strip():
        raise ValueError('Provide a positive frame and font size, a nonnegative stroke and visible text.')
    image = Image.new('RGBA', tuple(args.size))
    draw = ImageDraw.Draw(image)
    font = ImageFont.truetype(str(font_path), args.font_size)
    fill, outline = [ImageColor.getcolor(value, 'RGBA') for value in (args.color, args.stroke_color)]
    style = {'font': font, 'stroke_width': args.stroke}
    left, top, right, bottom = draw.multiline_textbbox((0, 0), args.text, **style)
    x, y = args.position
    if min(x, y) < 0 or x + right - left > image.width or y + bottom - top > image.height:
        raise ValueError('The title does not fit the frame at this position.')
    draw.multiline_text((x - left, y - top), args.text, fill=fill, stroke_fill=outline, **style)
    if image.getbbox() is None:
        raise ValueError('The rendered title is fully transparent.')
    with tempfile.TemporaryDirectory(prefix='.exovance-title-', dir=output.parent) as temp:
        staged = Path(temp) / output.name
        image.save(staged)
        finish(staged, output, args.overwrite)
    return {'output': str(output), 'size': list(image.size), 'position': list(args.position)}


def align_plate(args):
    try:
        import cv2
    except ImportError as error:
        raise ValueError('Plate alignment needs requirements-analysis.txt.') from error
    marked_path, clean_path = (require_file(path) for path in (args.frame, args.clean_plate))
    output = distinct_output(args.output, (marked_path, clean_path), args.overwrite)
    marked, clean = (np.array(png_pixels(path, 'RGB')) for path in (marked_path, clean_path))
    if output.suffix.lower() != '.png' or marked.shape != clean.shape:
        raise ValueError('Use equal-size source and clean PNG frames and a PNG output.')
    x, y, width, height = args.roi
    rows, cols = marked.shape[:2]
    if min(x, y) < 0 or min(width, height) <= 0 or x + width > cols or y + height > rows:
        raise ValueError('The restoration rectangle must fit inside the marked frame.')
    # Edges of a shifted frame can contain black padding, which biases alignment.
    border = max(3, round(min(rows, cols) * 0.05))
    background = np.zeros((rows, cols), dtype=np.uint8)
    background[border:-border, border:-border] = 255
    background[y:y + height, x:x + width] = 0
    gray_marked = cv2.cvtColor(marked, cv2.COLOR_RGB2GRAY)
    gray_clean = cv2.cvtColor(clean, cv2.COLOR_RGB2GRAY)
    models = {
        'translation': cv2.MOTION_TRANSLATION, 'euclidean': cv2.MOTION_EUCLIDEAN, 'affine': cv2.MOTION_AFFINE,
    }
    try:
        correlation, transform = cv2.findTransformECC(
            gray_clean, gray_marked, np.eye(2, 3, dtype=np.float32), models[args.model],
            (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 150, 1e-6), background, 5,
        )
    except cv2.error as error:
        raise ValueError('Alignment did not converge. Use a closer clean frame or align it manually.') from error
    if not math.isfinite(correlation) or correlation < 0.8:
        raise ValueError(f'Alignment confidence is too low ({correlation:.3f}). Use a closer clean frame.')
    coverage = cv2.warpAffine(np.ones((rows, cols), dtype=np.float32), transform, (cols, rows))
    if (coverage[y:y + height, x:x + width] < 0.999).any():
        raise ValueError('The aligned plate does not cover the whole restoration rectangle.')
    aligned = cv2.warpAffine(clean, transform, (cols, rows), flags=cv2.INTER_LINEAR)
    with tempfile.TemporaryDirectory(prefix='.exovance-align-', dir=output.parent) as temp:
        staged = Path(temp) / output.name
        Image.fromarray(aligned).save(staged)
        finish(staged, output, args.overwrite)
    return {'output': str(output), 'correlation': float(correlation), 'transform': transform.tolist()}


def make_mask(args):
    source, plate = (require_file(path) for path in (args.frame, args.clean_plate))
    output = distinct_output(args.output, (source, plate), args.overwrite)
    if output.suffix.lower() != '.png':
        raise ValueError('Save the mask as a PNG.')
    marked, clean = png_pixels(source, 'RGB'), png_pixels(plate, 'RGB')
    if marked.size != clean.size:
        raise ValueError('The source frame and clean frame must have the same size.')
    left, top, width, height = args.roi
    right, bottom = left + width, top + height
    if min(left, top) < 0 or min(width, height) <= 0 or right > marked.width or bottom > marked.height:
        raise ValueError('--roi must be a positive rectangle inside the frame.')
    if not 1 <= args.threshold <= 255 or not 0 <= args.expand <= 16:
        raise ValueError('Use a threshold from 1 to 255 and expansion from 0 to 16 pixels.')
    box = (left, top, right, bottom)
    reference = np.asarray(clean.crop(box), dtype=np.int16)
    marked_pixels = np.asarray(marked.crop(box), dtype=np.int16)
    difference = np.max(np.abs(marked_pixels - reference), axis=2)
    selected = Image.fromarray((difference >= args.threshold).astype(np.uint8) * 255)
    if args.expand:
        selected = selected.filter(ImageFilter.MaxFilter(2 * args.expand + 1))
    fraction = selected.histogram()[255] / (width * height)
    if not 0 < fraction < 1:
        raise ValueError('The ROI selected nothing or everything. Check alignment, threshold and expansion.')
    mask = Image.new('L', marked.size)
    mask.paste(selected, box)
    with tempfile.TemporaryDirectory(prefix='.exovance-mask-', dir=output.parent) as temp:
        staged = Path(temp) / output.name
        mask.save(staged)
        finish(staged, output, args.overwrite)
    return {'output': str(output), 'size': list(mask.size), 'selected_roi_fraction': round(fraction, 4)}


def stream_size(video):
    width, height = video['width'], video['height']
    rotation = rotation_degrees(video) % 360
    if rotation not in (0, 90, 180, 270):
        raise ValueError('Apply rotation to the source before preparing aligned layers.')
    return (height, width) if rotation in (90, 270) else (width, height)


def choose_stream(metadata):
    videos = video_streams(metadata)
    if len(videos) != 1:
        raise ValueError('Use one video stream per input.')
    return videos[0]


def stream_timing(metadata, video):
    container = metadata['format']
    video_length = duration_seconds(video.get('duration'))
    total_length = duration_seconds(container.get('duration'))
    rate = frame_rate(video.get('avg_frame_rate'))
    return video_length or total_length, total_length, rate


def inspect_layer(path, kind, size, source_video, duration, rate):
    if path.suffix.lower() == '.png':
        with Image.open(path) as image:
            if kind == 'title' and 'A' not in image.getbands() and 'transparency' not in image.info:
                raise ValueError('The replacement title needs a transparent PNG canvas.')
        mode = {'title': 'RGBA', 'mask': 'L', 'plate': 'RGB'}[kind]
        image = png_pixels(path, mode)
        if image.size != size:
            raise ValueError(f'The {kind} dimensions must match the displayed source.')
        if kind == 'mask' and image.getextrema() != (0, 255):
            raise ValueError('The mask must include protected black and fully replaced white pixels.')
        if kind == 'title' and image.getchannel('A').getextrema() == (0, 0):
            raise ValueError('The replacement title PNG is fully transparent.')
        return 0
    metadata = probe(path, strict=True)
    stream = choose_stream(metadata)
    if kind == 'title':
        check_alpha_sdr(stream)
    else:
        check_sdr(stream)
    if kind == 'mask' and stream['codec_name'] not in {'ffv1', 'rawvideo', 'png', 'qtrle'}:
        raise ValueError('Use a lossless video codec for a moving mask so its black and white values survive.')
    layer_length, _, layer_rate = stream_timing(metadata, stream)
    if stream_size(stream) != size:
        raise ValueError(f'The {kind} dimensions must match the displayed source.')
    source_cfr = rate is not None and frame_rate(source_video.get('r_frame_rate')) == rate
    layer_cfr = layer_rate is not None and frame_rate(stream.get('r_frame_rate')) == layer_rate
    if not source_cfr or not layer_cfr or layer_rate != rate:
        raise ValueError(f'Moving {kind} requires the same constant FPS as the source.')
    if layer_length is None or abs(layer_length - duration) > 0.5 / float(rate):
        raise ValueError(f'Moving {kind} must span the same timeline as the source.')
    return stream['index']


def filter_graph(indices, start, end, rate, moving_layers):
    source, plate, mask, *title = indices
    timing = f"enable='gte(t,{start})*lt(t,{end})'"

    def layer_pts(index):
        if index in moving_layers:
            # Matroska may round matching frame times to milliseconds. Use the
            # already-validated constant FPS to align video layers frame by frame.
            return f'settb={rate.denominator}/{rate.numerator},setpts=N'
        return 'setpts=PTS-STARTPTS'

    filters = [
        f'[0:{source}]format=gbrp[base]',
        f'[1:{plate}]{layer_pts(1)},format=gbrp[plate]',
        f'[2:{mask}]{layer_pts(2)},format=gray,format=gbrp[mask]',
        f'[base][plate][mask]maskedmerge={timing}[restored]',
    ]
    if title:
        filters += [
            f'[3:{title[0]}]{layer_pts(3)},format=rgba[title]',
            f'[restored][title]overlay=format=gbrp:{timing}[edited]',
        ]
        return ';'.join(filters), '[edited]'
    return ';'.join(filters), '[restored]'


REVIEW_TAG = 'EXOVANCE_REVIEW_V1'


def overlaps(one, other):
    return max(one[0], other[0]) < min(one[1], other[1])


def review_signature(layers, start, end):
    digests = []
    for path in layers[:3]:
        digest = hashlib.sha256()
        with path.open('rb') as source:
            for chunk in iter(lambda: source.read(1024 * 1024), b''):
                digest.update(chunk)
        digests.append(digest.hexdigest())
    return {'inputs': digests, 'edit': [start, end]}


def check_review(path, signature):
    metadata = probe(path, strict=True)
    tag = metadata['format'].get('tags', {}).get(REVIEW_TAG)
    try:
        record = json.loads(tag or 'null')
        times = tuple(float(t) for t in record['range'])
        valid = (
            {key: record[key] for key in signature} == signature
            and len(times) == 2 and all(math.isfinite(t) for t in times)
            and 0 <= times[0] < times[1] and overlaps(times, signature['edit'])
        )
    except (TypeError, KeyError, ValueError, OverflowError):
        valid = False
    streams = metadata['streams']
    if not valid or len(streams) != 1 or streams[0]['codec_type'] != 'video' or streams[0]['codec_name'] != 'ffv1':
        raise ValueError(f'{path.name}: use a title-free studio review for the same source, plate, mask and edit interval.')


def render(args):
    review = args.review
    if review is not None and args.title_overlay:
        raise ValueError('Review the restored background without --title-overlay.')
    layers = [require_file(p) for p in (args.source, args.clean_plate, args.mask)]
    if args.title_overlay:
        layers.append(require_file(args.title_overlay))
    reviewed = [require_file(path) for path in args.reviewed_background]
    output = distinct_output(args.output, [*layers, *reviewed], args.overwrite)
    suffix = output.suffix.lower()
    if review is not None and suffix != '.mkv':
        raise ValueError('Save the restoration review as an MKV.')
    valid_suffixes = ('.png',) if args.preview_at is not None else ('.mp4', '.mkv')
    if suffix not in valid_suffixes:
        raise ValueError('Use PNG for a preview, MKV for a lossless RGB master or MP4 for delivery.')
    metadata = probe(layers[0], strict=True)
    video = choose_stream(metadata)
    check_sdr(video)
    size = stream_size(video)
    if args.mode == 'remove' and suffix == '.mp4' and any(side % 2 for side in size):
        raise ValueError('Use an MKV master to preserve odd source dimensions.')
    duration, total_length, rate = stream_timing(metadata, video)
    if duration is None:
        raise ValueError('The input video must have a known duration.')
    end = duration if args.end is None else args.end
    if not math.isfinite(args.start) or not math.isfinite(end) or not 0 <= args.start < end <= duration:
        raise ValueError('The edit must lie inside the video timeline.')
    if args.preview_at is not None and not 0 <= args.preview_at < duration:
        raise ValueError('The preview time must lie inside the video timeline.')
    if review is not None:
        if not 0 <= review[0] < review[1] <= duration:
            raise ValueError('The review interval must lie inside the video timeline.')
        if not overlaps(review, (args.start, end)):
            raise ValueError('The review interval must overlap the restoration interval.')
    final = review is None and args.preview_at is None
    if reviewed and not (args.studio and final):
        raise ValueError('--reviewed-background applies to final removal or a final render with --studio.')
    if args.studio and final:
        if not reviewed:
            raise ValueError('Review the restored background first, then pass --reviewed-background.')
        signature = review_signature(layers, args.start, end)
        for path in reviewed:
            check_review(path, signature)
    if args.fps not in (None, 'source') and suffix != '.mp4':
        raise ValueError('--fps applies to final MP4 output. Previews and masters retain the source cadence.')
    fps = target_fps(args.fps, studio_mp4=args.studio and suffix == '.mp4')
    expected_rate = expected_fps(video, fps)
    output_size = delivery_size(*size, args.resolution) if suffix == '.mp4' else size
    source_start = float(video.get('start_time') or 0) - float(metadata['format'].get('start_time') or 0)
    if any(path.suffix.lower() != '.png' for path in layers[1:]) and abs(source_start) > 0.0005:
        raise ValueError('Align the source and moving layers to the same zero video timestamp first.')
    indices = [video['index']]
    indices.extend(inspect_layer(path, kind, size, video, duration, rate)
                   for path, kind in zip(layers[1:], ('plate', 'mask', 'title')))
    moving_layers = {index for index, path in enumerate(layers[1:], 1) if path.suffix.lower() != '.png'}
    filters, output_label = filter_graph(indices, args.start, end, rate, moving_layers)
    if review is not None:
        review_start, review_end = review
        filters += f';{output_label}trim=start={review_start}:end={review_end},setpts=PTS-STARTPTS[review]'
        output_label = '[review]'
    if output_size != size:
        width, height = output_size
        filters += f';{output_label}scale={width}:{height}:flags=lanczos[delivery]'
        output_label = '[delivery]'
    if fps is not None:
        filters += f';{output_label}fps={fps}[cadence]'
        output_label = '[cadence]'
    audio = [stream for stream in metadata['streams'] if stream['codec_type'] == 'audio']
    command = ['ffmpeg', '-nostdin', '-v', 'error', '-xerror', '-filter_complex_threads', '2']
    if review is not None:
        command += ['-abort_on', 'empty_output']
    for path in layers:
        command += ['-i', str(path)]
    command += ['-filter_complex', filters, '-map', output_label]
    if suffix == '.png':
        command += ['-ss', str(args.preview_at), '-frames:v', '1', '-pix_fmt', 'rgb24', '-threads', '1', '-update', '1']
    else:
        command += ['-fps_mode', 'passthrough']
        # A fine filter time base avoids rounding VFR timestamps. The default
        # CFR encoder time base also maintains the final sample duration.
        if expected_rate is None:
            command += ['-enc_time_base:v', 'filter']
        if suffix == '.mkv':
            command += ['-c:v', 'ffv1', '-level', '3', '-pix_fmt', 'bgr0']
            if review is None:
                command += ['-map', '0:a?', '-c:a', 'copy']
            elif args.studio:
                record = {**review_signature(layers, args.start, end), 'range': review}
                command += ['-metadata', f'{REVIEW_TAG}={json.dumps(record, separators=(",", ":"))}']
        else:
            command += mp4_audio_options(audio)
            command += ['-c:v', 'libx264', '-crf', '16', '-preset', 'medium', '-pix_fmt', 'yuv420p',
                        '-movflags', '+faststart']
    with tempfile.TemporaryDirectory(prefix='.exovance-replace-', dir=output.parent) as temp:
        staged = Path(temp) / output.name
        run([*command, str(staged)], fail_on_stderr=True)
        report = {'output': str(output), 'size': list(output_size), 'source_size': list(size),
                  'start': args.start, 'end': end, 'operation': 'replace' if args.title_overlay else 'remove'}
        if review is not None:
            report['review'] = {'start': review_start, 'end': review_end}
        if suffix == '.mp4':
            expected_total = total_length if len(audio) + 1 == len(metadata['streams']) else None
            report['verification'] = verify_export(
                staged, size=output_size, fps=expected_rate, duration=expected_total, video_duration=duration,
                audio_required=bool(audio), audio_streams=len(audio),
            )
        finish(staged, output, args.overwrite)
        return report


def add_render_arguments(parser):
    parser.add_argument('source', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--clean-plate', type=Path, required=True)
    parser.add_argument('--mask', type=Path, required=True)
    parser.add_argument('--start', type=float, default=0)
    parser.add_argument('--end', type=float)
    preview = parser.add_mutually_exclusive_group()
    preview.add_argument('--preview-at', type=float)
    preview.add_argument('--review', type=float, nargs=2, metavar=('FROM', 'TO'),
                         help='Save an MKV excerpt at source size without a title or audio.')
    parser.add_argument('--reviewed-background', type=Path, action='append', default=[],
                        help='Confirm the matching review MKV was watched. Repeat for multiple reviews.')
    parser.add_argument('--overwrite', action='store_true')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest='mode', required=True)
    align = modes.add_parser('align', help='Align a clean PNG using features outside the restoration rectangle.')
    align.add_argument('frame', type=Path)
    align.add_argument('clean_plate', type=Path)
    align.add_argument('output', type=Path)
    align.add_argument('--roi', type=int, nargs=4, required=True, metavar=('X', 'Y', 'WIDTH', 'HEIGHT'))
    align.add_argument('--model', choices=['translation', 'euclidean', 'affine'], default='translation')
    align.add_argument('--overwrite', action='store_true')
    align.set_defaults(handler=align_plate)

    mask = modes.add_parser('mask', help='Build a narrow mask from the difference between two aligned PNG frames.')
    mask.add_argument('frame', type=Path)
    mask.add_argument('clean_plate', type=Path)
    mask.add_argument('output', type=Path)
    mask.add_argument('--roi', type=int, nargs=4, required=True, metavar=('X', 'Y', 'WIDTH', 'HEIGHT'))
    mask.add_argument('--threshold', type=int, default=8, help='Minimum per-channel difference, from 1 to 255.')
    mask.add_argument('--expand', type=int, default=1, help='Expand the difference mask to include glyph edges.')
    mask.add_argument('--overwrite', action='store_true')
    mask.set_defaults(handler=make_mask)

    title = modes.add_parser('title', help='Render replacement text to a full-frame transparent PNG.')
    title.add_argument('output', type=Path)
    title.add_argument('--size', type=int, nargs=2, required=True, metavar=('WIDTH', 'HEIGHT'))
    title.add_argument('--text', required=True)
    title.add_argument('--font', type=Path, required=True)
    title.add_argument('--font-size', type=int, required=True)
    title.add_argument('--position', type=int, nargs=2, required=True, metavar=('X', 'Y'))
    title.add_argument('--color', default='white')
    title.add_argument('--stroke', type=int, default=0)
    title.add_argument('--stroke-color', default='black')
    title.add_argument('--overwrite', action='store_true')
    title.set_defaults(handler=make_title)

    composite = modes.add_parser('render', help='Composite the clean plate and replacement title.')
    add_render_arguments(composite)
    composite.add_argument('--title-overlay', type=Path)
    composite.add_argument('--resolution', choices=RESOLUTIONS, default='1080p',
                           help='Minimum MP4 resolution. PNG previews and MKV masters keep the source size.')
    composite.add_argument('--fps', type=parse_fps, help='MP4 FPS (e.g. 60, 30000/1001 or source).')
    composite.add_argument('--studio', action='store_true',
                           help='Use 60 FPS for MP4 by default and require an approved background review for delivery.')
    composite.set_defaults(handler=render)

    remove = modes.add_parser('remove', help='Restore the background and deliver at source size and cadence.')
    add_render_arguments(remove)
    remove.set_defaults(handler=render, studio=True, title_overlay=None, resolution='source', fps='source')
    args = parser.parse_args()
    try:
        report = args.handler(args)
    except (OSError, RuntimeError, ValueError) as error:
        parser.exit(1, f'Text replacement failed: {error}\n')
    print(json.dumps(report, ensure_ascii=False))


if __name__ == '__main__':
    main()
