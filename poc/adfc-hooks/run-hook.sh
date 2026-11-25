# ADFC hook launcher -- POSIX sh, sourced from hooks.json with ADFC_HOOK set.
#
# Runs adfc/hook.py with Entrabot's own .venv Python, because the label lookup goes
# through Entrabot's Work IQ provider (Agent User auth + audit). Fails closed: if the
# hook name is wrong or there is no .venv Python, it exits 2, which blocks the tool call.

PYTHONUTF8=1
export PYTHONUTF8
PYTHONIOENCODING=utf-8
export PYTHONIOENCODING

adfc_root="${CLAUDE_PLUGIN_ROOT:-$(dirname "$0")}"
adfc_project="${CLAUDE_PROJECT_DIR:-.}"

case "${ADFC_HOOK:-}" in
    pre_read | post_read) ;;
    *)
        echo "adfc launcher: invalid hook name; blocking" >&2
        exit 2
        ;;
esac

for adfc_py in "$adfc_project/.venv/bin/python3" "$adfc_project/.venv/Scripts/python.exe"; do
    if [ -f "$adfc_py" ] && [ -x "$adfc_py" ]; then
        exec "$adfc_py" "$adfc_root/adfc/hook.py" "$ADFC_HOOK"
    fi
done

echo "adfc launcher: no Entrabot .venv Python under $adfc_project; blocking" >&2
exit 2
