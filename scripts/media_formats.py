"""Pixel format constraints for the SDR compositor and transparent titles."""


ALPHA_FORMATS = {
    'rgba', 'argb', 'abgr', 'bgra', 'gbrap', 'yuva420p', 'yuva422p', 'yuva444p',
    # ProRes 4444 from HyperFrames and other motion renderers.
    'yuva444p10le', 'yuva444p12le', 'gbrap10le', 'gbrap12le',
}


def check_color_space(video):
    if video.get('color_transfer') in ('smpte2084', 'arib-std-b67') or video.get('color_primaries') == 'bt2020':
        raise ValueError('Use an HDR-aware compositor for HDR or BT.2020 sources.')


def check_sdr(video):
    check_color_space(video)
    if video.get('pix_fmt') not in {
        'yuv420p', 'yuvj420p', 'nv12', 'yuv422p', 'yuvj422p', 'yuv444p', 'yuvj444p',
        'gbrp', 'gbrap', 'rgb24', 'rgba', 'argb', 'abgr', 'bgr24', 'bgr0', 'bgra', 'gray',
        'yuva420p', 'yuva422p', 'yuva444p',
    }:
        raise ValueError('The SDR compositor expects standard 8-bit footage.')


def check_alpha_sdr(video):
    check_color_space(video)
    if video.get('pix_fmt') not in ALPHA_FORMATS:
        raise ValueError('A moving title needs a video stream with alpha, such as ProRes 4444.')
