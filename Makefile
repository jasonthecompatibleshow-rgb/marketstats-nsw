# One entry point: `make` = download (skips existing) + build data + tiles.
PY := .venv/bin/python
PORT ?= 8765

all: data

.venv/bin/python:
	python3 -m venv .venv && .venv/bin/pip install -q -r requirements.txt

download: .venv/bin/python
	$(PY) etl/download.py

data: download
	$(PY) etl/build.py && $(PY) etl/heads.py && $(PY) etl/planning_build.py --copy-only

refresh: .venv/bin/python   ## force re-download of latest DCJ quarter, RBA, AIHW + rebuild
	$(PY) etl/download.py --force && $(PY) etl/build.py && $(PY) etl/heads.py && $(PY) etl/planning_build.py --copy-only

serve:
	$(PY) serve.py $(PORT)

screenshots:
	$(PY) -m playwright install chromium >/dev/null && $(PY) etl/screenshot.py http://localhost:$(PORT)/

check:
	$(PY) etl/check.py

report:   ## gearing + top movers using the site's own JS engine
	node etl/report.js

POSTCODE ?= 2127
report-pdf:   ## suburb investment report PDF: make report-pdf POSTCODE=2127 [WHITE_LABEL="Acme Mortgage Brokers"]
	$(PY) etl/generate_report.py $(POSTCODE) $(if $(WHITE_LABEL),--white-label "$(WHITE_LABEL)")

planning: .venv/bin/python   ## NSW planning overlays (zoning, flood, bush fire, heritage) -> web/data/planning-*.pmtiles + planning.json
	$(PY) etl/planning_download.py && $(PY) etl/planning_build.py

planning-refresh: .venv/bin/python   ## force re-download of planning layers + rebuild
	$(PY) etl/planning_download.py --force && $(PY) etl/planning_build.py

publish:   ## push built web/ to gh-pages (GitHub Pages preview)
	bash etl/publish_pages.sh

clean:
	rm -rf data-out web/data

.PHONY: all download data refresh serve screenshots check report report-pdf planning planning-refresh publish clean
