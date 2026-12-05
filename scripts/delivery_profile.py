"""Frame cadence and audio settings for image-edit exports."""

import argparse
from fractions import Fraction

from verify_export import frame_rate


def parse_fps(value):
    if value == 'source':
        return value
    rate = frame_rate(value)
    if rate is None:
        raise argparse.ArgumentTypeError('use a positive FPS or source')
    return rate


def target_fps(requested, *, studio_mp4):
    if requested == 'source':
        return None
    if requested is None and studio_mp4:
        return Fraction(60)
    return requested


def expected_fps(stream, target):
    if target is not None:
        return target
    average = frame_rate(stream.get('avg_frame_rate'))
    return average if average == frame_rate(stream.get('r_frame_rate')) else None


def mp4_audio_options(streams):
    options = ['-map', '0:a?', '-c:a', 'copy']
    for index, stream in enumerate(streams):
        if stream['codec_name'] != 'aac':
            options.extend([f'-c:a:{index}', 'aac', f'-b:a:{index}', '192k'])
    return options
