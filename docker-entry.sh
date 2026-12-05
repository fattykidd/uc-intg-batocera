#!/bin/bash
set -eintg-batocera

cd /app
exec python -u intg-batocera/driver.py
