def match_resource(pattern, resource):
    if pattern == '*':
        return True
    if pattern.endswith('*'):
        return resource.startswith(pattern[:-1])
    return pattern == resource
