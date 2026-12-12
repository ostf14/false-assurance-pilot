"""Run a pilot test file with tiktoken replaced by a rough estimate.
Only the mock model counts tokens with tiktoken; the encoding file host is blocked
in this container. The estimate does not enter any checked value."""
import runpy, sys
import inspect_ai.model._model as m
m.count_text_tokens = lambda text: max(1, len(text) // 4)
script = sys.argv[1]
sys.argv = sys.argv[1:]
runpy.run_path(script, run_name="__main__")
