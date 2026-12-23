from collections import OrderedDict


class Cycle(ValueError):
    pass


def order(tasks):
    """`tasks` maps each task to the ones that go before it. With several options, the alphabet decides."""
    waiting = {name: set(before) for name, before in tasks.items()}
    for before in tasks.values():
        for name in before:
            waiting.setdefault(name, set())
    out = []
    while waiting:
        ready = sorted(name for name, before in waiting.items() if not before)
        if not ready:
            raise Cycle(", ".join(sorted(waiting)))
        name = ready[0]
        out.append(name)
        del waiting[name]
        for before in waiting.values():
            before.discard(name)
    return out


def finish(tasks, hours):
    """The hour when each task ends if everything that can go at once does."""
    out = {}
    for name in order(tasks):
        out[name] = max((out[b] for b in tasks.get(name, ())), default=0) + hours[name]
    return out


class Cache:
    """Keeps the last `size` things that were used."""

    def __init__(self, size):
        if size < 1:
            raise ValueError("size has to be at least 1")
        self.size, self._data = size, OrderedDict()
        self.hits = self.misses = 0

    def get(self, key, default=None):
        if key not in self._data:
            self.misses += 1
            return default
        self.hits += 1
        self._data.move_to_end(key)
        return self._data[key]

    def put(self, key, value):
        self._data[key] = value
        self._data.move_to_end(key)
        if len(self._data) > self.size:
            self._data.popitem(last=False)

    def __len__(self):
        return len(self._data)
