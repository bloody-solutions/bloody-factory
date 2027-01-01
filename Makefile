BLOOD ?= blood
PYTHON ?= python3
ENGINE = build/factory-engine
.PHONY: all worker studio demo check clean
all: $(ENGINE)

$(ENGINE): $(wildcard *.blood)
	mkdir -p build
	$(BLOOD) build -o $@

worker: $(ENGINE)
	$(PYTHON) -B factory.py worker $(ARGS)

studio: $(ENGINE)
	$(PYTHON) -B factory.py studio

demo: $(ENGINE)
	$(PYTHON) -B factory.py demo -o build/balcony.zip

check: $(ENGINE)
	$(BLOOD) check
	$(BLOOD) lint
	$(BLOOD) test --engine native
	$(PYTHON) -B -m unittest discover -v

clean:
	rm -f $(ENGINE)
