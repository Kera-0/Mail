PYTHON ?= python
HOST ?=127.0.0.1
PORT ?=8000

.PHONY: install run dev

install:
	$(PYTHON) launch.py --install

run:
	$(PYTHON) launch.py --host $(HOST) --port $(PORT)

dev:
	$(PYTHON) launch.py --host $(HOST) --port $(PORT) --reload
