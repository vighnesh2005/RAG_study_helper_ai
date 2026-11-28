PYTHON ?= python

.PHONY: all index index-no-ast benchmarks eval chronograph nosha figures paper test clean

all: index index-no-ast benchmarks eval chronograph nosha figures paper

index:
	$(PYTHON) -m src.indexer.cli --repos click flask httpx requests rich --commits 200

index-no-ast:
	$(PYTHON) -m src.indexer.cli --repos click flask httpx requests rich --commits 200 --no-ast --index-dir data/index_no_ast

benchmarks:
	$(PYTHON) -m src.eval.build_historyqa --per-type 50 --sanity 20
	$(PYTHON) -m src.eval.build_localization --n 50
	$(PYTHON) -m src.eval.build_coupling_bench --n 50

eval:
	$(PYTHON) -m src.eval.run_experiments

chronograph:
	$(PYTHON) -m src.eval.run_chronograph_eval

nosha:
	$(PYTHON) -m src.eval.run_nosha_eval

figures:
	$(PYTHON) -m src.eval.generate_figures_and_tables

paper:
	cd paper && pdflatex -interaction=nonstopmode GenAI_IIITDM2026.tex && bibtex GenAI_IIITDM2026 && pdflatex -interaction=nonstopmode GenAI_IIITDM2026.tex && pdflatex -interaction=nonstopmode GenAI_IIITDM2026.tex

test:
	$(PYTHON) -m tests.test_dual_state_and_cache
	$(PYTHON) -m tests.smoke_test

clean:
	rm -rf data/index data/index_no_ast results/
