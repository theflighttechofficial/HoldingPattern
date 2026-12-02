MONTH ?= 2026-11-01..2026-11-30
START ?= 2026-11-01
END ?= 2026-11-30

.PHONY: install test backfill process train report live serve site
install:
	pip install -e ".[all]"
test:
	pytest -q
backfill:
	hp backfill --date $(MONTH)
process:
	hp process-history --date $(MONTH)
train:
	hp train
report:
	hp report --start $(START) --end $(END) --out reports/chennai-skies.html
live:
	docker compose up -d --build
serve:
	hp serve
site:
	hp export-site
