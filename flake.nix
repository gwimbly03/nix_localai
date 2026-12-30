{
  description = "Local CUDA inference, media tools and OpenCode for NixOS";
  inputs.nixpkgs.url = "github:nixos/nixpkgs/nixos-unstable";

  outputs = { self, nixpkgs }: {
    checks.x86_64-linux = import ./tests/checks.nix {
      pkgs = nixpkgs.legacyPackages.x86_64-linux;
      helpers = self.packages.x86_64-linux.local-ai;
    };
    nixosModules.default = import ./modules/nixos;
    homeManagerModules.default = import ./modules/home-manager/opencode.nix;
    packages.x86_64-linux.local-ai = import ./package.nix { pkgs = nixpkgs.legacyPackages.x86_64-linux; };
    packages.x86_64-linux.opencode-share = import ./tools/share.nix {
      pkgs = nixpkgs.legacyPackages.x86_64-linux;
    };
    packages.x86_64-linux.default = nixpkgs.legacyPackages.x86_64-linux.writeText "models.ini" (import ./config/qwen-profiles.nix)
    .ini;
  };
}
