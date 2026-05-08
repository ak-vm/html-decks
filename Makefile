# ------------------------------------------------------------------------------------------------
# -- Makefile for setting up the html_decks project --
# ------------------------------------------------------------------------------------------------

# Conda environment name (override with: make ENV_NAME=my_env setup)
ENV_NAME ?= html_decks

# All runtime config is taken from .env. The shell snippets below
# source .env at the top of every `run*` target so APP_HOST, APP_PORT,
# WEB_CONCURRENCY, etc. come straight from the env file.
#
# Defaults applied if a key is missing from .env:
#   APP_HOST          0.0.0.0 (dev) / 127.0.0.1 (run-prod)
#   APP_PORT          8000
#   WEB_CONCURRENCY   2  (gunicorn worker processes, run-prod only)
#   UVICORN_THREADS   1  (threads per worker, run-prod only)

GREEN := \033[0;32m
RED := \033[0;31m
YELLOW := \033[0;33m
GREY := \033[0;90m
RESET := \033[0m

.PHONY: env install_deps init_db setup clean-setup run run-prod test clean help ensure_env_file ga-oauth-login

help:
	@echo ""
	@echo "$(GREEN)html_decks - Make targets$(RESET)"
	@echo "  $(YELLOW)make setup$(RESET)         Create conda env, install deps, init DB, ensure .env exists"
	@echo "  $(YELLOW)make run$(RESET)           Run dev server (uvicorn --reload, reads APP_HOST/APP_PORT from .env)"
	@echo "  $(YELLOW)make run-prod$(RESET)      Run prod server (gunicorn + uvicorn workers, TZ=UTC, reads .env)"
	@echo "  $(YELLOW)make test$(RESET)          Run the pytest API test suite"
	@echo "  $(YELLOW)make env$(RESET)           Create the conda environment from environment.yml"
	@echo "  $(YELLOW)make install_deps$(RESET)  pip install -r requirements.txt into the env"
	@echo "  $(YELLOW)make init_db$(RESET)       Create SQLite DB + tables (idempotent)"
	@echo "  $(YELLOW)make clean$(RESET)         Remove the conda env and local caches"
	@echo "  $(YELLOW)make clean-setup$(RESET)   clean + setup"
	@echo "  $(YELLOW)make ga-oauth-login$(RESET) Run the one-time GA4 OAuth consent (Desktop-app flow) on your laptop"
	@echo ""
	@echo "$(GREY)To change host/port/workers: edit .env (APP_HOST, APP_PORT, WEB_CONCURRENCY, UVICORN_THREADS).$(RESET)"
	@echo ""

# Internal: copy .env.example -> .env if .env doesn't exist yet.
ensure_env_file:
	@if [ ! -f .env ]; then \
		if [ ! -f .env.example ]; then \
			echo "$(RED)Missing .env.example - cannot bootstrap .env.$(RESET)"; \
			exit 1; \
		fi; \
		cp .env.example .env; \
		echo "$(YELLOW)Created .env from .env.example.$(RESET)"; \
		echo "$(YELLOW)EDIT IT NOW: set SECRET_KEY, ADMIN_USERNAME, ADMIN_PASSWORD before running.$(RESET)"; \
	fi

env:
	@if [ -n "$$CONDA_DEFAULT_ENV" ]; then \
		echo "$(RED)Error: Please deactivate your Conda environment first with 'conda deactivate'.$(RESET)"; \
		exit 1; \
	fi
	@echo "$(GREY)--------------------------------env--------------------------------$(RESET)"
	@echo "$(GREEN)Creating Conda environment '$(ENV_NAME)' ...$(RESET)"
	@if conda env list | grep -q "$(ENV_NAME)"; then \
		echo "$(YELLOW)Environment '$(ENV_NAME)' already exists.$(RESET)"; \
		echo "$(YELLOW)Continuing without recreation.$(RESET)"; \
	else \
		conda env create -f environment.yml -n $(ENV_NAME) --verbose; \
	fi
	@echo "$(GREY)--------------------------------done--------------------------------$(RESET)"

install_deps:
	@echo "$(GREY)-------------------------------install_deps-------------------------------$(RESET)"
	@echo "$(GREEN)Installing dependencies from requirements.txt in '$(ENV_NAME)'...$(RESET)"
	@conda run -n $(ENV_NAME) pip install --upgrade pip
	@conda run -n $(ENV_NAME) pip install -r requirements.txt
	@echo "$(GREY)--------------------------------done--------------------------------$(RESET)"

init_db: ensure_env_file
	@echo "$(GREY)--------------------------------init_db--------------------------------$(RESET)"
	@echo "$(YELLOW)Database: db/html_decks.sqlite (SQLite, WAL mode at runtime)$(RESET)"
	@echo "$(GREEN)Safe to re-run - existing tables/rows are preserved.$(RESET)"
	@if [ -n "$$CONDA_DEFAULT_ENV" ]; then \
		python -m scripts.init_db; \
	else \
		conda run -n $(ENV_NAME) python -m scripts.init_db; \
	fi
	@echo "$(GREEN)init_db complete.$(RESET)"
	@echo "$(GREY)--------------------------------done--------------------------------$(RESET)"

run: ensure_env_file
	@echo "$(GREY)--------------------------------run--------------------------------$(RESET)"
	@echo "$(GREEN)Starting html_decks DEV server (uvicorn --reload) ...$(RESET)"
	@echo "$(YELLOW)  Mode    : --reload (auto-restart on file changes)$(RESET)"
	@echo "$(YELLOW)  Config  : APP_HOST / APP_PORT read from .env$(RESET)"
	@echo "$(GREY)--------------------------------------------------------------------$(RESET)"
	@set -a; . ./.env; set +a; \
	HOST="$${APP_HOST:-0.0.0.0}"; PORT="$${APP_PORT:-8000}"; \
	echo "  Listening on http://$$HOST:$$PORT"; \
	if [ -n "$$CONDA_DEFAULT_ENV" ]; then \
		TZ=UTC uvicorn main:app --host "$$HOST" --port "$$PORT" --reload; \
	else \
		TZ=UTC conda run -n $(ENV_NAME) --no-capture-output uvicorn main:app --host "$$HOST" --port "$$PORT" --reload; \
	fi

run-prod: ensure_env_file
	@echo "$(GREY)------------------------------run-prod------------------------------$(RESET)"
	@echo "$(GREEN)Starting html_decks PROD server (gunicorn + uvicorn workers) ...$(RESET)"
	@echo "$(YELLOW)  Config           : APP_HOST / APP_PORT / WEB_CONCURRENCY / UVICORN_THREADS read from .env$(RESET)"
	@echo "$(YELLOW)  Timezone         : UTC$(RESET)"
	@echo "$(GREY)  Stop with Ctrl+C. For systemd-managed runs see DEPLOYMENT.md.$(RESET)"
	@echo "$(GREY)--------------------------------------------------------------------$(RESET)"
	@set -a; . ./.env; set +a; \
	HOST="$${APP_HOST:-127.0.0.1}"; PORT="$${APP_PORT:-8000}"; \
	WORKERS="$${WEB_CONCURRENCY:-2}"; THREADS="$${UVICORN_THREADS:-1}"; \
	echo "  Bind             : $$HOST:$$PORT  (front this with nginx/ALB on 443)"; \
	echo "  Worker processes : $$WORKERS"; \
	echo "  Threads / worker : $$THREADS"; \
	if [ -n "$$CONDA_DEFAULT_ENV" ]; then \
		TZ=UTC gunicorn main:app \
			--workers "$$WORKERS" \
			--threads "$$THREADS" \
			--worker-class uvicorn.workers.UvicornWorker \
			--bind "$$HOST:$$PORT" \
			--timeout 60 \
			--graceful-timeout 30 \
			--keep-alive 5 \
			--access-logfile - \
			--error-logfile - \
			--forwarded-allow-ips 127.0.0.1; \
	else \
		TZ=UTC conda run -n $(ENV_NAME) --no-capture-output gunicorn main:app \
			--workers "$$WORKERS" \
			--threads "$$THREADS" \
			--worker-class uvicorn.workers.UvicornWorker \
			--bind "$$HOST:$$PORT" \
			--timeout 60 \
			--graceful-timeout 30 \
			--keep-alive 5 \
			--access-logfile - \
			--error-logfile - \
			--forwarded-allow-ips 127.0.0.1; \
	fi

test:
	@echo "$(GREY)--------------------------------test--------------------------------$(RESET)"
	@echo "$(GREEN)Running API test suite (pytest) ...$(RESET)"
	@if [ -n "$$CONDA_DEFAULT_ENV" ]; then \
		pytest -v; \
	else \
		conda run -n $(ENV_NAME) --no-capture-output pytest -v; \
	fi
	@echo "$(GREY)--------------------------------done--------------------------------$(RESET)"

# Run this on YOUR LAPTOP (not the prod server). It opens a browser tab,
# you sign in with the Google account that has access to the GA4
# property, and the resulting refresh token is written to
# GA_OAUTH_TOKEN_FILE in .env (default: data/ga_oauth_token.json).
# Copy that file to the production server when done.
ga-oauth-login: ensure_env_file
	@echo "$(GREY)----------------------------ga-oauth-login----------------------------$(RESET)"
	@echo "$(GREEN)One-time Google Analytics OAuth consent$(RESET)"
	@echo "$(YELLOW)  Make sure GA_OAUTH_CLIENT_ID + GA_OAUTH_CLIENT_SECRET are set in .env$(RESET)"
	@echo "$(YELLOW)  A browser tab will open for you to sign in.$(RESET)"
	@echo ""
	@set -a; . ./.env; set +a; \
	if [ -n "$$CONDA_DEFAULT_ENV" ]; then \
		python -m scripts.ga_oauth_login; \
	else \
		conda run -n $(ENV_NAME) --no-capture-output python -m scripts.ga_oauth_login; \
	fi
	@echo "$(GREY)--------------------------------done--------------------------------$(RESET)"

setup: env install_deps init_db
	@echo ""
	@echo "$(GREEN)Setup complete.$(RESET)"
	@echo "$(YELLOW)Next steps:$(RESET)"
	@echo "  1. Edit $(YELLOW).env$(RESET): set SECRET_KEY, ADMIN_USERNAME, ADMIN_PASSWORD, COOKIE_SECURE, etc."
	@echo "  2. Run $(YELLOW)make run$(RESET) (dev) or $(YELLOW)make run-prod$(RESET) (gunicorn + uvicorn, TZ=UTC)."

clean-setup: clean env install_deps init_db

clean:
	@if [ -n "$$CONDA_DEFAULT_ENV" ]; then \
		echo "$(RED)Error: Please deactivate your Conda environment first with 'conda deactivate'.$(RESET)"; \
		exit 1; \
	fi
	@echo "$(GREY)--------------------------------clean--------------------------------$(RESET)"
	@(conda env remove -n $(ENV_NAME) --yes 2>/dev/null && echo "Environment '$(ENV_NAME)' removed successfully") || echo "Environment '$(ENV_NAME)' does not exist"
	@find . -type f -name "*.pyc" -delete
	@find . -type d -name "__pycache__" -exec rm -r {} + 2>/dev/null || true
	@find . -type d -name "*.egg-info" -exec rm -r {} + 2>/dev/null || true
	@rm -rf .pytest_cache .coverage htmlcov .mypy_cache .ruff_cache 2>/dev/null || true
	@echo "$(YELLOW)NOTE: db/html_decks.sqlite, data/decks/, and .env are preserved.$(RESET)"
	@echo "$(YELLOW)      Delete them manually if you want a totally fresh state.$(RESET)"
	@echo "Clean complete"
	@echo "$(GREY)--------------------------------done--------------------------------$(RESET)"
