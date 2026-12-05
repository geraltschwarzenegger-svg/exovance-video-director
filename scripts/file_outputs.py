"""Stage and publish media artifacts without replacing their inputs."""


def require_file(path):
    if not path.is_file():
        raise ValueError(f'File not found: {path}')
    return path.resolve()


def distinct_output(path, inputs, overwrite):
    output = path.resolve()
    if output in inputs:
        raise ValueError('Use a separate output path.')
    if output.exists() and not overwrite:
        raise ValueError('Output exists. Choose a new version or pass --overwrite.')
    output.parent.mkdir(parents=True, exist_ok=True)
    return output


def finish(staged, output, overwrite):
    if not staged.is_file() or not staged.stat().st_size:
        raise RuntimeError('No output was rendered. Check the preview time or input timeline.')
    if overwrite:
        staged.replace(output)
    else:
        # Publish atomically without replacing a file another render may have created.
        output.hardlink_to(staged)
