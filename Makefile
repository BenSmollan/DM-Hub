.PHONY: dev test build start replay

dev:            ## backend + frontend with hot reload
	./dev.sh

test:           ## backend tests + frontend typecheck
	cd backend && .venv/bin/python -m pytest -q
	cd frontend && npx tsc --noEmit

build:          ## production build of the UI (served by the backend)
	cd frontend && npm run build

start: build    ## single process on http://localhost:8000
	cd backend && .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000

replay:         ## replay a transcript fixture through the app (prints what was stored)
	cd backend && .venv/bin/python scripts/replay_transcript.py fixtures/demo_session.jsonl
