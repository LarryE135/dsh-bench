from dataclasses import replace
from adapters.baselines import FullStateMemoryAdapter
class SameRef(FullStateMemoryAdapter):
    def metadata(self):
        return replace(super().metadata(), plugin_id="same-ref-as-subprocess")
