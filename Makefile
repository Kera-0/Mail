PYTHON ?= python
HOST ?=127.0.0.1
PORT ?=8000

.PHONY: install run dev

install:
	$(PYTHON) -m pip install -r requirements.txt

run:
	@echo.
	@echo Letterbox запускается...
	@echo Интерфейс: http://$(HOST):$(PORT)
	@echo Swagger:   http://$(HOST):$(PORT)/docs
	@echo.
	$(PYTHON) -m uvicorn main:app --host $(HOST) --port $(PORT)

dev:
	$(PYTHON) -m uvicorn main:app --host $(HOST) --port $(PORT) --reload
