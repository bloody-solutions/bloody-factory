BLOOD ?= blood
FACTORY := build/factory
export BLOOD_CPU ?= generic
.PHONY: all check typecheck lint test benchmark clean
all: $(FACTORY)

$(FACTORY): $(wildcard *.blood) Makefile
	mkdir -p build
	$(BLOOD) build -o $@

check: typecheck lint test
typecheck:
	$(BLOOD) check
lint:
	$(BLOOD) lint
test: $(FACTORY)
	$(BLOOD) test --engine native
benchmark: $(FACTORY)
	$(FACTORY) benchmark
clean:
	rm -f $(FACTORY)
