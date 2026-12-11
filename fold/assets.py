from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent / 'web'
STATIC = {'/': ('board.html', 'text/html'), '/board.css': ('board.css', 'text/css'),
          '/board.js': ('board.js', 'text/javascript'), '/ribbon.js': ('ribbon.js', 'text/javascript'),
          '/controls.js': ('controls.js', 'text/javascript'), '/client.js': ('client.js', 'text/javascript'),
          '/verification.js': ('verification.js', 'text/javascript')}


def asset(path):
    name, kind = STATIC[path]
    return (ROOT / name).read_bytes(), kind + '; charset=utf-8'
