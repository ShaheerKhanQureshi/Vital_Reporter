export CLVCR_DATA_DIR=$(mktemp -d)
cd "$(dirname "$0")/.."
python3 run_app.py > /tmp/app_stdout.txt 2>&1 &
PID=$!
python3 scripts/smoke_http.py --data-dir $CLVCR_DATA_DIR --pid $PID
echo "exit=$?"
wait $PID 2>/dev/null; echo "app exited code $?"
