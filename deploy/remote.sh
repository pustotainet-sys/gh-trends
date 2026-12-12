#!/usr/bin/env bash
# Выполняется на сервере от root (через deploy.sh): setup — первичная установка, update — выкладка.
set -euo pipefail

MODE="${1:?setup|update}"
REPO_URL="${2:-}"
APP_DIR=/opt/gh-trends
APP_USER=ghtrends
SERVICE=gh-trends-bot
UV="$APP_DIR/.uv/bin/uv"

as_app() {
    sudo -u "$APP_USER" env HOME="$APP_DIR" \
        UV_PYTHON_INSTALL_DIR="$APP_DIR/.uv/python" UV_CACHE_DIR="$APP_DIR/.uv/cache" "$@"
}

sync_env() {
    as_app "$UV" sync --frozen --no-dev --extra bot --project "$APP_DIR"
}

if [ "$MODE" = "setup" ]; then
    : "${REPO_URL:?нужен URL репозитория}"
    command -v git >/dev/null || { apt-get update -qq && apt-get install -y -qq git; }
    id "$APP_USER" >/dev/null 2>&1 \
        || useradd --system --home-dir "$APP_DIR" --shell /usr/sbin/nologin "$APP_USER"
    install -d -o "$APP_USER" -g "$APP_USER" "$APP_DIR"
    [ -d "$APP_DIR/.git" ] || as_app git clone --quiet "$REPO_URL" "$APP_DIR"
    if [ ! -x "$UV" ]; then
        curl -LsSf https://astral.sh/uv/install.sh \
            | as_app env UV_UNMANAGED_INSTALL="$APP_DIR/.uv/bin" sh
    fi
    sync_env
    if [ ! -f "$APP_DIR/.env" ]; then
        install -m 600 -o "$APP_USER" -g "$APP_USER" "$APP_DIR/.env.example" "$APP_DIR/.env"
    fi
    install -m 644 "$APP_DIR/deploy/$SERVICE.service" "/etc/systemd/system/$SERVICE.service"
    systemctl daemon-reload
    systemctl enable --quiet "$SERVICE"
    if grep -q '^TELEGRAM_BOT_TOKEN=.\+' "$APP_DIR/.env"; then
        systemctl restart "$SERVICE"
    else
        echo "Заполни $APP_DIR/.env (TELEGRAM_BOT_TOKEN, TELEGRAM_ALLOWED_CHATS), затем: deploy.sh"
    fi
elif [ "$MODE" = "update" ]; then
    as_app git -C "$APP_DIR" pull --ff-only --quiet
    sync_env
    install -m 644 "$APP_DIR/deploy/$SERVICE.service" "/etc/systemd/system/$SERVICE.service"
    systemctl daemon-reload
    systemctl restart "$SERVICE"
else
    echo "неизвестный режим: $MODE" >&2
    exit 2
fi

systemctl --no-pager --lines=5 status "$SERVICE" || true
