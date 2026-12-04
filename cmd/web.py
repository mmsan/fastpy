'''开启 web'''
# >> explorer
import f


def main(arg):
    """Start the HTTP server with the current project's Python interpreter."""

    currentDir = f.states.focusWindow.dir


    f.cmd(f'cd /d "{currentDir}" && start "" "{f.sys.executable}" -m http.server')


if __name__ == '__main__':
    main('')
