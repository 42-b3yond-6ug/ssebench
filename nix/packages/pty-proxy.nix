{ pkgs, flake, ... }:
pkgs.buildGo126Module {
  pname = "pty-proxy";
  inherit (flake.lib) version;
  src = ../../webui/pty-proxy;
  proxyVendor = true;
  vendorHash = "sha256-g1QVr/rV849GEz+klUIrH+PV2cgTuu4lPzwWp+FK65U=";

  env.CGO_ENABLED = 0;
  ldflags = [
    "-s"
    "-w"
    "-X main.version=${flake.lib.version}"
  ];

  meta = {
    description = "Gives the SSEBench web UI terminal a real PTY inside a run container";
    homepage = "https://github.com/42-b3yond-6ug/ssebench";
    license = pkgs.lib.licenses.asl20;
    mainProgram = "pty-proxy";
  };
}
