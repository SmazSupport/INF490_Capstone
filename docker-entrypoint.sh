#!/bin/bash
set -e

mkdir -p /app/data
python main.py &
exec python dashboard/app.py
