{ lib }:
let
  start = lib.splitString "<!-- shared-start -->" (builtins.readFile ../runtime/AGENTS.md);
  end = lib.splitString "<!-- shared-end -->" (builtins.elemAt start 1);
in
assert builtins.length start == 2 && builtins.length end == 2;
lib.trim (builtins.head end)
