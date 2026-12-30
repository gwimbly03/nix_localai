{ pkgs, helpers }:
let
  check = name: args: pkgs.runCommand "local-ai-${name}" {
    nativeBuildInputs = [ pkgs.jq pkgs.curl pkgs.gnugrep pkgs.gawk pkgs.gnused pkgs.bash ];
    GIF_FONT = "${pkgs.dejavu_fonts.minimal}/share/fonts/truetype/DejaVuSans.ttf";
    GIF_FFMPEG = "${pkgs.ffmpeg}/bin/ffmpeg";
  } ''
    bash ${./. + "/${name}.sh"} ${args}
    touch "$out"
  '';
in {
  sharing = check "sharing" "${helpers}/bin/opencode-share";
  media = check "media" helpers;
}
