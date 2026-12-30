{ pkgs }:
pkgs.writeShellScriptBin "opencode-share" ''
  export SHARE_BIN="$0"
  export PATH="${
    pkgs.lib.makeBinPath [
      pkgs.systemd
      pkgs.tailscale
      pkgs.opencode
    ]
  }:$PATH"
  exec ${import ../package.nix { inherit pkgs; }}/bin/opencode-share "$@"
''
