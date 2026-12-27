PY ?= .venv/bin/python
CXX ?= clang++
CXXFLAGS ?= -std=c++17 -O2 -Wall -Wextra -ffp-contract=off

FW_SRC = firmware/esp32_dispatcher/src/planner.cpp firmware/esp32_dispatcher/src/json.cpp \
         firmware/esp32_dispatcher/src/traffic.cpp firmware/esp32_dispatcher/src/twin.cpp \
         firmware/esp32_dispatcher/src/sync.cpp firmware/esp32_dispatcher/src/protocol.cpp
.PHONY: native test test-fast coverage gui benchmark generate simulate clean

native: build/host_dispatcher build/wifi_sim

build/host_dispatcher: firmware/host/host_dispatcher.cpp $(FW_SRC) firmware/esp32_dispatcher/src/*.h
	mkdir -p build
	$(CXX) $(CXXFLAGS) -o $@ firmware/host/host_dispatcher.cpp $(FW_SRC)

build/wifi_sim: firmware/host/wifi_sim.cpp firmware/esp32_dispatcher/src/wifi_ctl.cpp firmware/esp32_dispatcher/src/wifi_ctl.h
	mkdir -p build
	$(CXX) $(CXXFLAGS) -o $@ firmware/host/wifi_sim.cpp firmware/esp32_dispatcher/src/wifi_ctl.cpp

test: native
	$(PY) -m pytest

test-fast:
	$(PY) -m pytest -m "not slow"

coverage: native
	$(PY) -m pytest --cov=elevator_sim --cov-report=term-missing

generate:
	$(PY) -m elevator_sim generate

simulate:
	$(PY) -m elevator_sim simulate

gui:
	$(PY) -m elevator_sim gui

benchmark:
	$(PY) tools/benchmark.py

clean:
	rm -rf build .pytest_cache .coverage htmlcov
