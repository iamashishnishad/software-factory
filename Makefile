.PHONY: install doctor setup migrate sandbox demo ui api worker check
install:
	./install.sh
doctor:
	uv run factory doctor
setup:
	uv sync
	docker compose up -d --wait
	$(MAKE) migrate sandbox
migrate:
	uv run alembic upgrade head
sandbox:
	docker build -t factory-sandbox:latest sandbox
demo:
	mkdir -p var/repos
	test ! -e var/repos/demo-api
	cp -r examples/demo-api var/repos/demo-api
	cd var/repos/demo-api && git init -q -b main && git add -A && \
	  git -c user.name=demo -c user.email=demo@localhost commit -qm "Initial commit"
ui:
	uv run factory ui
api:
	uv run factory api
worker:
	uv run factory worker
check:
	uv run ruff check .
	uv run ruff format --check .
	uv run mypy
	uv run pytest -q
