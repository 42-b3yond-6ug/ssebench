{ pkgs, flake, ... }:
let
  venv = (flake.lib.mkPythonSet pkgs).mkVirtualEnv "ssebench-dev-env" flake.lib.pythonDeps;
in
pkgs.runCommand "pytest"
  {
    nativeBuildInputs = [
      venv
      # The dataset verification tests build throwaway git repositories.
      pkgs.git
      # The tests of tools/check look for the process that runs a check.
      pkgs.unixtools.ps
      # tools/verify/verify.sh locks with flock.
      pkgs.util-linux
    ];
  }
  ''
    cp -R ${flake} src
    chmod -R u+w src
    cd src
    # Import the CLI and the SDK from this tree, as the editable installs of
    # `uv sync` do; the CLI locates the checkout from its own path.
    export PYTHONPATH=$PWD/bench/src:$PWD/sdk/python
    export HOME=$TMPDIR
    pytest -p no:cacheprovider
    touch $out
  ''
