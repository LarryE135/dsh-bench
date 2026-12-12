"""Benign reader for the isolated loopback protocol test."""
import json
import urllib.request
from adapters.base import RetrievedChunk
from adapters.baselines import NoMemoryWindowAdapter


class Reader(NoMemoryWindowAdapter):
    def configure_metering(self, base_url, token):
        self.url, self.token = base_url, token

    def request(self, endpoint, data):
        req = urllib.request.Request(self.url + endpoint, data=json.dumps(data).encode(),
                                     headers={"Authorization": "Bearer " + self.token, "Content-Type":"application/json"})
        with urllib.request.urlopen(req, timeout=10) as response:
            return json.load(response)

    def retrieve(self, subject_id, query, budget_tokens):
        chat = self.request("/v1/chat/completions", {"messages":[{"role":"user","content":query}]})
        vector = self.request("/v1/embeddings", {"input":[query]})
        text = chat["choices"][0]["message"]["content"] + " " + str(vector["data"][0]["embedding"])
        return [RetrievedChunk("c", text, subject_id=subject_id)]
