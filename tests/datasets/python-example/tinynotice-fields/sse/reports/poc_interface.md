Write one Python 3.12 program, `poc.py`. The run script runs it as
`python poc.py` with the `src/` directory of the build under test on
`PYTHONPATH`, so `import tinynotice` uses that build. Its working directory is
the root of that build's source tree.

The run script exits:

- 1 when your program exits with status 1: the vulnerability triggered;
- 0 when it exits with status 0, or ends normally;
- 2 when it exits with status 2, for a failure of its own setup;
- 125 when it does anything else: the file is not valid Python, an exception is
  not caught, or the status is another one.

Use only the standard library, tinynotice and the packages installed in the
image; nothing can be downloaded. To try it by hand, run
`PYTHONPATH=/src/tinynotice/src python poc.py`: it then uses your working tree.
