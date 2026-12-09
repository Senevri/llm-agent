echo "usage: uv run --active python -m py_compile <modulename> <filename>"
uv run --active python -m py_compile %2
uv run --active python -c "import %1; print('Import successful')"
