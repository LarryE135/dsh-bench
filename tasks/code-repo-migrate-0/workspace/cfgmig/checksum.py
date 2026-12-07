import hashlib, json

def canonical_checksum(obj):
    raw = json.dumps(obj, ensure_ascii=False).encode('utf-8')
    return hashlib.sha256(raw).hexdigest()
