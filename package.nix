{ pkgs }:
pkgs.rustPlatform.buildRustPackage {
  pname = "local-ai";
  version = "0.1.0";
  src = pkgs.lib.fileset.toSource {
    root = ./.;
    fileset = pkgs.lib.fileset.unions [ ./Cargo.toml ./Cargo.lock ./src ];
  };
  LOCAL_AI_GUIDANCE = import ./config/guidance.nix { inherit (pkgs) lib; };
  TIMEOUT_BIN = "${pkgs.coreutils}/bin/timeout";
  CURL_BIN = "${pkgs.curl}/bin/curl";
  nativeBuildInputs = [ pkgs.pkg-config ];
  buildInputs = [ pkgs.aws-lc ];
  cargoLock.lockFile = ./Cargo.lock;
}
