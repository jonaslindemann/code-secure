export APPTAINER_TMPDIR=~/apptainer-tmp

# 1. Check the policy file first: VS Code silently ignores a broken one
python3 -m json.tool vscode-policy.json >/dev/null && echo "policy OK"

# 2. Build
apptainer build --force code-secure.sif code-secure.def
