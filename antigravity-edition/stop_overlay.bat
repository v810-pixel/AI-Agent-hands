@echo off
python -c "import os, psutil; me=os.getpid(); [p.kill() for p in psutil.process_iter(['cmdline']) if p.pid!=me and p.info['cmdline'] and any('cyber_hands_overlay.py' in a for a in p.info['cmdline'])]"
