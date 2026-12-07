import importlib.util, os
_p = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts", "replay.py")
_spec = importlib.util.spec_from_file_location("replay", _p)
replay = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(replay)
