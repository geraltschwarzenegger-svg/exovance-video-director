#!/usr/bin/env python3
"""Render an editable JSON cut list with source sound, music and reviewed subtitles."""
import argparse
from dataclasses import dataclass
from fractions import Fraction
import json
from pathlib import Path
import shutil
import tempfile

from file_outputs import distinct_output, finish, require_file
from media_formats import check_alpha_sdr, check_sdr
from verify_export import duration_seconds, frame_rate, probe, rotation_degrees, run, verify_export, video_streams


def fields(value, allowed, context):
    if not isinstance(value, dict):
        raise ValueError(f'{context} must be a JSON object.')
    unknown = value.keys() - set(allowed.split())
    if unknown:
        raise ValueError(f'Unknown {context} field(s): {", ".join(sorted(unknown))}.')
    return value


def number(value, name):
    if isinstance(value, bool):
        raise ValueError(f'{name} must be a finite number.')
    try:
        return Fraction(str(value))
    except (ValueError, ZeroDivisionError):
        raise ValueError(f'{name} must be a finite number.') from None


def gain(spec, name, default):
    result = number(spec.get('gain_db', default), f'{name}.gain_db')
    if not -90 <= result <= 24:
        raise ValueError(f'{name}.gain_db must be between -90 and +24 dB.')
    return result


def timestamp(value):
    return f'{float(value):.9f}'


def media_path(root, value, name):
    if not isinstance(value, str) or not value:
        raise ValueError(f'{name} must be a local file path.')
    return require_file(root / value)


def first_audio(metadata):
    return next((s for s in metadata['streams'] if s['codec_type'] == 'audio'), None)


@dataclass
class Clip:
    source: Path
    start: Fraction
    end: Fraction
    first_frame: int
    end_frame: int
    video: dict
    audio: dict | None
    gain_db: Fraction


@dataclass
class Music:
    source: Path
    start: Fraction
    gain_db: Fraction
    stream: dict


def read_plan(path):
    plan = fields(json.loads(path.read_text(encoding='utf-8-sig')), 'size fps framing clips music subtitles overlay', 'plan')
    size = plan.get('size')
    if not isinstance(size, list) or len(size) != 2 or any(type(side) is not int or side < 2 or side % 2 for side in size):
        raise ValueError('size must contain an even width and height in pixels.')
    fps = frame_rate(str(plan.get('fps', 60)))
    if fps is None:
        raise ValueError('fps must be a positive number or fraction.')
    framing = plan.get('framing', 'fit')
    if framing not in ('fit', 'fill'):
        raise ValueError('framing must be fit or fill.')

    entries = plan.get('clips')
    if not isinstance(entries, list) or not entries:
        raise ValueError('clips must be a nonempty array.')
    clips, metadata_cache = [], {}
    elapsed = Fraction()
    for i, entry in enumerate(entries, 1):
        name = f'clip {i}'
        spec = fields(entry, 'file start end audio gain_db', name)
        file = media_path(path.parent, spec.get('file'), f'{name}.file')
        if file not in metadata_cache:
            metadata_cache[file] = probe(file, strict=True)
        meta = metadata_cache[file]
        videos = video_streams(meta)
        if len(videos) != 1:
            raise ValueError(f'{name} requires exactly one video stream: {file.name}.')
        video = videos[0]
        check_sdr(video)
        if rotation_degrees(video) % 90:
            raise ValueError(f'{name} requires a source with a standard display rotation.')
        start = number(spec.get('start', 0), f'{name}.start')
        length = duration_seconds(video.get('duration')) or duration_seconds(meta['format'].get('duration'))
        end = number(spec.get('end', length), f'{name}.end')
        if not 0 <= start < end or length is not None and float(end) > length + 0.001:
            raise ValueError(f'{name} has a range outside the source video.')
        audio_on = spec.get('audio', True)
        if type(audio_on) is not bool:
            raise ValueError(f'{name}.audio must be true or false.')
        audio = first_audio(meta) if audio_on else None
        container_start = float(meta['format'].get('start_time') or 0)
        if audio:
            video_start = float(video.get('start_time') or container_start)
            if abs(video_start - container_start) > 0.001:
                raise ValueError(f'{name} has a video start offset. Align its audio and video before editing.')
            audio_start = float(audio.get('start_time') or container_start) - container_start
            audio_duration = duration_seconds(audio.get('duration'))
            if float(end) <= audio_start or audio_duration is not None and float(start) >= audio_start + audio_duration:
                audio = None
        first_frame = round(elapsed * fps)
        elapsed += end - start
        end_frame = round(elapsed * fps)
        if first_frame == end_frame:
            raise ValueError(f'{name} is too short to occupy a frame at {fps} FPS.')
        clips.append(Clip(file, start, end, first_frame, end_frame, video, audio, gain(spec, name, 0)))

    music = None
    if 'music' in plan:
        spec = fields(plan['music'], 'file start gain_db', 'music')
        file = media_path(path.parent, spec.get('file'), 'music.file')
        metadata = probe(file, strict=True)
        stream = first_audio(metadata)
        start = number(spec.get('start', 0), 'music.start')
        length = duration_seconds(stream.get('duration')) if stream else None
        length = length or duration_seconds(metadata['format'].get('duration'))
        if not stream or start < 0 or length is not None and float(start) >= length:
            raise ValueError('music needs an audio stream and a start timestamp inside it.')
        music = Music(file, start, gain(spec, 'music', -12), stream)

    subtitles = None
    if 'subtitles' in plan:
        subtitles = media_path(path.parent, plan['subtitles'], 'subtitles')
        if subtitles.suffix.lower() != '.srt':
            raise ValueError('Use a reviewed UTF-8 SRT file for subtitles.')
    overlay = None
    if 'overlay' in plan:
        file = media_path(path.parent, plan['overlay'], 'overlay')
        metadata = probe(file, strict=True)
        videos = video_streams(metadata)
        if len(videos) != 1:
            raise ValueError('The overlay needs exactly one video stream.')
        stream = videos[0]
        check_alpha_sdr(stream)
        if rotation_degrees(stream) % 360 or [stream['width'], stream['height']] != size:
            raise ValueError('The overlay must have the delivery canvas size and no rotation.')
        if any(frame_rate(stream.get(key)) != fps for key in ('avg_frame_rate', 'r_frame_rate')):
            raise ValueError('The overlay must have the same constant FPS as the timeline.')
        length = duration_seconds(stream.get('duration')) or duration_seconds(metadata['format'].get('duration'))
        if length is None or abs(length - clips[-1].end_frame / fps) > float(1 / (2 * fps)):
            raise ValueError('The overlay must span the full timeline from time zero.')
        overlay = (file, stream['index'])
    return tuple(size), fps, framing, clips, music, subtitles, overlay


def frame_geometry(size, framing):
    width, height = size
    # Normalize anamorphic sources to square pixels before fitting the canvas.
    square = 'scale=w=round(iw*sar/2)*2:h=ih,setsar=1'
    if framing == 'fit':
        return (
            f'{square},scale={width}:{height}:force_original_aspect_ratio=decrease:force_divisible_by=2,'
            f'pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1'
        )
    return (
        f'{square},scale={width}:{height}:force_original_aspect_ratio=increase:force_divisible_by=2,'
        f'crop={width}:{height},setsar=1'
    )


def audio_format(stream, start, end, seconds, gain_db):
    return (
        f'{stream}aresample=48000:async=1:first_pts=0,atrim=start={timestamp(start)}:end={timestamp(end)},'
        'asetpts=PTS-STARTPTS,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,'
        f'volume={timestamp(gain_db)}dB,apad,atrim=duration={timestamp(seconds)}'
    )


def ffmpeg_graph(size, fps, framing, clips, music, subtitles, overlay):
    filters, video_labels, audio_labels = [], [], []
    has_source_audio = any(clip.audio for clip in clips)
    for i, clip in enumerate(clips):
        count = clip.end_frame - clip.first_frame
        filters.append(
            f'[{i}:{clip.video["index"]}]setpts=PTS-STARTPTS,'
            f'trim=start={timestamp(clip.start)}:end={timestamp(clip.end)},setpts=PTS-STARTPTS,'
            f'fps={fps}:start_time=0,{frame_geometry(size, framing)},'
            f'tpad=stop_mode=clone:stop=1,trim=end_frame={count},format=yuv420p[v{i}]'
        )
        video_labels.append(f'[v{i}]')
        if has_source_audio:
            length = Fraction(count) / fps
            if clip.audio:
                audio = audio_format(f'[{i}:{clip.audio["index"]}]', clip.start, clip.end, length, clip.gain_db)
            else:
                audio = f'anullsrc=r=48000:cl=stereo,atrim=duration={timestamp(length)}'
            filters.append(f'{audio}[a{i}]')
            audio_labels.append(f'[a{i}]')
    filters.append(f'{"".join(video_labels)}concat=n={len(clips)}:v=1:a=0,setpts=N/(({fps})*TB)[cut]')
    visual = '[cut]'
    if overlay:
        overlay_input = len(clips) + int(bool(music))
        filters.append(f'[{overlay_input}:{overlay[1]}]setpts=PTS-STARTPTS,format=rgba[title]')
        filters.append(f'{visual}[title]overlay=eof_action=pass:format=auto[with_title]')
        visual = '[with_title]'
    visual_filter = 'null'
    if subtitles:
        visual_filter = (
            "subtitles=filename=captions.srt:charenc=UTF-8:"
            "force_style='FontName=DejaVu Sans,FontSize=24,Outline=1,Shadow=0,MarginV=18'"
        )
    filters.append(f'{visual}{visual_filter}[video]')

    total = Fraction(clips[-1].end_frame) / fps
    mix = []
    if has_source_audio:
        filters.append(f'{"".join(audio_labels)}concat=n={len(clips)}:v=0:a=1[source_audio]')
        mix.append('[source_audio]')
    if music:
        bed = audio_format(
            f'[{len(clips)}:{music.stream["index"]}]', music.start, music.start + total, total, music.gain_db,
        )
        filters.append(f'{bed}[music]')
        mix.append('[music]')
    if mix:
        limiter = 'alimiter=limit=0.891251:level=0:latency=1'
        if len(mix) == 1:
            filters.append(f'{mix[0]}{limiter}[audio]')
        else:
            filters.append(f'{"".join(mix)}amix=inputs=2:duration=first:normalize=0,{limiter}[audio]')
    return ';'.join(filters), bool(mix), total


def render(plan, output, overwrite):
    size, fps, framing, clips, music, subtitles, overlay = read_plan(plan)
    graph, audio, total = ffmpeg_graph(size, fps, framing, clips, music, subtitles, overlay)
    report = {
        'size': list(size), 'fps': str(fps), 'frames': clips[-1].end_frame,
        'duration_seconds': float(total), 'audio': audio,
        'cuts': [
            {'file': str(c.source), 'source_start': float(c.start), 'source_end': float(c.end),
             'start_frame': c.first_frame, 'end_frame': c.end_frame}
            for c in clips
        ],
    }
    if output is None:
        return report
    inputs = [plan, *(c.source for c in clips)]
    if music:
        inputs.append(music.source)
    if subtitles:
        inputs.append(subtitles)
    if overlay:
        inputs.append(overlay[0])
    if output.suffix.lower() != '.mp4':
        raise ValueError('The timeline output must be an MP4.')
    target = distinct_output(output, inputs, overwrite)
    command = ['ffmpeg', '-nostdin', '-v', 'error', '-xerror', '-filter_complex_threads', '2']
    for clip in clips:
        command += ['-threads', '2', '-i', str(clip.source)]
    if music:
        command += ['-i', str(music.source)]
    if overlay:
        command += ['-i', str(overlay[0])]
    command += [
        '-filter_complex', graph, '-map', '[video]', '-c:v', 'libx264', '-threads', '4',
        '-preset', 'medium', '-crf', '18', '-pix_fmt', 'yuv420p', '-r', str(fps),
    ]
    if audio:
        command += ['-map', '[audio]', '-c:a', 'aac', '-b:a', '192k']
    with tempfile.TemporaryDirectory(prefix='.exovance-edit-', dir=target.parent) as temp:
        staging = Path(temp)
        if subtitles:
            shutil.copyfile(subtitles, staging / 'captions.srt')
        staged = staging / 'delivery.mp4'
        run([*command, '-movflags', '+faststart', str(staged)], cwd=staging, fail_on_stderr=True)
        report['verification'] = verify_export(
            staged, size=size, fps=fps, duration=float(total), video_duration=float(total), audio_required=audio, audio_streams=int(audio),
        )
        # The general validator allows duration rounding. Exact cut timing requires an exact frame count.
        if int(video_streams(probe(staged, strict=True))[0].get('nb_frames') or 0) != report['frames']:
            raise RuntimeError(f'Timeline export did not contain exactly {report["frames"]} frames.')
        finish(staged, target, overwrite)
    report['output'] = str(target)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('plan', type=Path)
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument('--output', type=Path)
    target.add_argument('--check', action='store_true', help='Probe assets and report cut positions without rendering.')
    parser.add_argument('--overwrite', action='store_true')
    args = parser.parse_args()
    try:
        result = render(require_file(args.plan), args.output, args.overwrite)
    except (OSError, RuntimeError, ValueError, OverflowError) as error:
        parser.exit(1, f'Timeline failed: {error}\n')
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
