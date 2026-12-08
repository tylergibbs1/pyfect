import pyfect as fx
from pyfect import ignore_file, platform
from pyfect import path_filter as pf
from pyfect.file_system import FileSystem
from pyfect.path import Path
from pyfect.result import Err, Ok

# A selection keeps what an including pattern matches; "!" patterns exclude, the last match wins.
sources = pf.select(["src/**/*.py", "!**/test_*.py"])
print(pf.excludes(sources, "src/app.py"), pf.excludes(sources, "src/test_app.py"))

# Ignore files parse into filters, matched without touching the file system.
ignored = ignore_file.gitignore("__pycache__/\n*.log\n!keep.log\n")
print(pf.excludes(ignored, "src/debug.log"), pf.excludes(ignored, "keep.log"))
match ignore_file.dockerignore("build\n!build/app\n"):
    case Ok(docker):
        print(pf.excludes(docker, "build/tmp"), pf.excludes(docker, "build/app"))
    case Err(error):
        raise AssertionError(error)


@fx.fn
def program():
    fs = yield from FileSystem()
    path = yield from Path()
    root = yield from fs.make_temp_directory_scoped(prefix="filters-")
    for name in ["src/app.py", "src/test_app.py", "src/debug.log", "src/__pycache__/app.pyc"]:
        yield from fs.make_directory(path.dirname(path.join(root, name)), recursive=True)
        yield from fs.write_file_string(path.join(root, name), "")
    # glob takes a filter: here the sources the .gitignore doesn't ignore.
    print((yield from fs.glob(pf.restrict(sources, ignored), root=root)))
    # Or a list of patterns. Results are relative to root, and an excluded directory
    # (src/__pycache__) is not read.
    print((yield from fs.glob(["**", "!**/__pycache__"], root=root)))


fx.run_main(fx.scoped(program()).pipe(fx.provide(platform.layer)))
