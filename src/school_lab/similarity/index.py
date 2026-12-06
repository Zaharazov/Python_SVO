from collections import defaultdict
from collections.abc import Mapping, Set

from ..hashing import stable_hash
from .features import Feature

class TokenIndex:
    implementation_version = "1"

    def __init__(
        self, feature_index: Mapping[str, Set[Feature]], *,
        config: dict[str, object], corpus_hash: str,
    ) -> None:
        self._features = {identifier: frozenset(values) for identifier, values in feature_index.items()}
        postings: dict[Feature, set[str]] = defaultdict(set)
        for identifier, values in self._features.items():
            for value in values:
                postings[value].add(identifier)
        self._postings = {feature: frozenset(identifiers) for feature, identifiers in postings.items()}
        self.config_hash = stable_hash(config)
        self.corpus_hash = corpus_hash
        self.version = stable_hash({
            "implementation_version": self.implementation_version,
            "config_hash": self.config_hash,
            "corpus_hash": self.corpus_hash,
            "features": {identifier: sorted(values) for identifier, values in self._features.items()},
        })

    def candidate_ids(self, query_id: str) -> frozenset[str]:
        result: set[str] = set()
        for feature in self._features[query_id]:
            result.update(self._postings.get(feature, ()))
        result.discard(query_id)
        return frozenset(result)