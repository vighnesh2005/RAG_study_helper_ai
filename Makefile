PYTHON ?= backend/venv/Scripts/python.exe

.PHONY: all index index-no-ast benchmarks eval figures paper clean

all: index index-no-ast benchmarks eval figures paper

index:
	$(PYTHON) -m src.indexer.cli --repos click flask httpx requests rich --commits 200

index-no-ast:
	$(PYTHON) -m src.indexer.cli --repos click flask httpx requests rich --commits 200 --no-ast --index-dir data/index_no_ast

benchmarks:
	$(PYTHON) -m src.eval.build_historyqa --per-type 50 --sanity 20
	$(PYTHON) -m src.eval.build_localization --n 50

eval:
	$(PYTHON) -m src.eval.run_experiments

figures:
	$(PYTHON) -m src.eval.generate_figures_and_tables

paper:
	cd paper && pdflatex -interaction=nonstopmode main.tex && pdflatex -interaction=nonstopmode main.tex

clean:
	rm -rf data/index data/index_no_ast results/
