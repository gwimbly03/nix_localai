{ pkgs }:
let
  python = pkgs.python3.withPackages (ps: [ ps.markdown-it-py ]);
  src = pkgs.runCommand "opencode-share-source" { } ''
    mkdir -p "$out"
    cp ${./share.py} "$out/share.py"
    cp ${./share.css} "$out/share.css"
  '';
in
pkgs.writeShellScriptBin "opencode-share" ''
  export SHARE_BIN="$0"
  export SHARE_FILTER="${import ../package.nix { inherit pkgs; }}/bin/share-filter"
  export PATH="${
    pkgs.lib.makeBinPath [
      pkgs.systemd
      pkgs.tailscale
      pkgs.opencode
    ]
  }:$PATH"
  exec ${python}/bin/python3 -I -B ${src}/share.py "$@"
''
