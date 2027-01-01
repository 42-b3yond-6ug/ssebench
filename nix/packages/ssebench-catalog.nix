{ pkgs, flake, ... }:
let
  inherit (pkgs) lib;
  root = ../..;
in
pkgs.buildGo126Module {
  pname = "ssebench-catalog";
  inherit (flake.lib) version;
  # The tests load the pilot manifest and images lock from the dataset.
  src = lib.fileset.toSource {
    inherit root;
    fileset = lib.fileset.unions [
      (root + "/catalog")
      (root + "/datasets/pilot/manifest.json")
      (root + "/datasets/pilot/images.lock.json")
    ];
  };
  modRoot = "catalog";
  proxyVendor = true;
  vendorHash = "sha256-YDhFF0ajOnwXzIdDxrw7qtOu+qjCa1nA4nRhWz7NX4A=";
  env.CGO_ENABLED = 0;
  ldflags = [
    "-s"
    "-w"
    "-X main.version=${flake.lib.version}"
  ];

  meta = {
    description = "SSEBench task catalog: serves a dataset manifest over HTTP";
    homepage = "https://github.com/42-b3yond-6ug/ssebench";
    license = lib.licenses.asl20;
    mainProgram = "ssebench-catalog";
  };
}
