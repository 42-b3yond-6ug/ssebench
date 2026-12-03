# Statically linked so the one binary runs in every task image, whatever libc it has.
{ pkgs, flake, ... }:
let
  inherit (pkgs) lib;
  root = ../..;
in
pkgs.pkgsStatic.rustPlatform.buildRustPackage {
  pname = "ssebench-daemon";
  inherit (flake.lib) version;

  src = lib.fileset.toSource {
    inherit root;
    fileset = lib.fileset.unions [
      (root + "/Cargo.toml")
      (root + "/Cargo.lock")
      (root + "/sdk/daemon")
    ];
  };
  cargoLock.lockFile = root + "/Cargo.lock";

  # The diff tests run git in throwaway repositories.
  nativeCheckInputs = [ pkgs.git ];

  # The build sandbox refuses to set set-id bits, which the first test does,
  # and has no grep on the default PATH that the second one's cleared
  # environment falls back to.
  checkFlags = [
    "--skip"
    "skips_fifos_and_drops_set_id_bits"
    "--skip"
    "grep_searches_inside_the_tree_only"
  ];

  cargoBuildFlags = [
    "--bin"
    "ssebench-daemon"
  ];

  meta = {
    description = "SSEBench daemon: build, PoC and test actions over a Unix socket and HTTP";
    homepage = "https://github.com/42-b3yond-6ug/ssebench";
    license = lib.licenses.asl20;
    mainProgram = "ssebench-daemon";
    platforms = lib.platforms.linux;
  };
}
