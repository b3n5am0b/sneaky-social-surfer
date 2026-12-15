# Sneaky Social Surfer POC2 development shell.
#
#   nix-shell            # drop into the dev environment
#
# Covers everything POC2_BRIEF.md needs: FastAPI backend, worker, yt-dlp +
# ffmpeg media path, SQLite, and the Vite/React/Tailwind PWA.
#
# To pin, replace the default below with a fetchTarball of a known nixpkgs rev.
{ pkgs ? import <nixpkgs> { } }:

let
  # Backend runtime. Everything the api + worker services import.
  python = pkgs.python3.withPackages (ps: with ps; [
    fastapi
    uvicorn
    pydantic
    pydantic-settings
    python-multipart   # cookie-file upload from the Settings screen
    aiosqlite
    httpx
    apscheduler        # worker fetch loop / per-platform intervals
  ]);
in
pkgs.mkShell {
  name = "sneaky-social-surfer-poc2";

  packages = with pkgs; [
    python

    # Media retrieval. ffmpeg is REQUIRED, not optional -- without it video
    # tops out at the progressive rendition (POC2_BRIEF.md section 2).
    yt-dlp
    ffmpeg
    gallery-dl

    # Database. The app uses the stdlib/aiosqlite driver; this is the CLI for
    # poking at /data/sneaky-social-surfer.db by hand.
    sqlite

    # Frontend: React + Vite + TypeScript + Tailwind.
    nodejs_22

    # Deployment target is `docker compose up`.
    docker-compose

    # Shell-side helpers used while developing and verifying.
    curl
    jq
    file               # magic-byte sniffing of downloaded media
    ruff               # 100-char lines, import order
  ];

  shellHook = ''
    # The directory holding shell.nix, not $PWD: entering the shell from
    # frontend/ must not create a second data/ tree there.
    export PROJECT_ROOT="${toString ./.}"

    # Local (non-Docker) run targets, mirroring the container layout. These are
    # read directly by sneaky_social_surfer.config.Settings, so `uvicorn sneaky_social_surfer.api:app`
    # from backend/ works without a .env file.
    export DB_PATH="$PROJECT_ROOT/data/sneaky-social-surfer.db"
    export VAULT_DIR="$PROJECT_ROOT/data/vault"
    export STATIC_DIR="$PROJECT_ROOT/frontend/dist"
    mkdir -p "$VAULT_DIR/media" "$VAULT_DIR/cookies"
    chmod 700 "$VAULT_DIR/cookies"

    # Keep npm's global installs and caches inside the project.
    export NPM_CONFIG_PREFIX="$PROJECT_ROOT/.npm-global"
    export PATH="$NPM_CONFIG_PREFIX/bin:$PATH"

    export PYTHONDONTWRITEBYTECODE=1
    export PYTHONPATH="$PROJECT_ROOT:''${PYTHONPATH:-}"

    echo "Sneaky Social Surfer POC2 dev shell"
    echo "  python     $(python3 --version 2>&1 | cut -d' ' -f2) + fastapi/uvicorn/aiosqlite/httpx"
    echo "  node       $(node --version)   npm $(npm --version)"
    echo "  yt-dlp     $(yt-dlp --version)"
    echo "  ffmpeg     $(ffmpeg -version 2>/dev/null | head -1 | cut -d' ' -f3)"
    echo "  sqlite     $(sqlite3 --version | cut -d' ' -f1)"
    if docker info >/dev/null 2>&1; then
      echo "  docker     daemon reachable"
    else
      echo "  docker     daemon NOT reachable (compose build/up will fail)"
    fi
    echo "  vault      $VAULT_DIR"
  '';
}
