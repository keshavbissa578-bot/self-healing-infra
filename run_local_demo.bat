@echo off
echo Starting Self-Healing Infrastructure Dashboard (Simulator Mode)...
echo Open http://127.0.0.1:8080 in your browser once started.
python -m healer.cli --config config/config.simulator.yaml serve --host 127.0.0.1 --port 8080
pause
