"""Host-injected vector validation and cosine similarity for semantic/hybrid retrieval."""
import math

from .exceptions import ValidationError


def validate_vector(vector):
    if not isinstance(vector, (list, tuple)) or not vector:
        raise ValidationError("embedding vector must be a nonempty list or tuple of finite numbers")
    result = []
    for value in vector:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValidationError("embedding vector elements must be finite numbers")
        item = float(value)
        if not math.isfinite(item):
            raise ValidationError("embedding vector elements must be finite numbers")
        result.append(item)
    return result


def cosine_similarity(a, b):
    if len(a) != len(b):
        raise ValidationError(f"embedding dimension mismatch: query has {len(a)}, stored has {len(b)}")
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return sum(x * y for x, y in zip(a, b)) / (norm_a * norm_b)


def embedding_text(record):
    return f"{record['subject']} {record['key']} {record['kind']} {record['status']} {record['text']}"


def validate_retrieval_options(mode, semantic_weight, min_score):
    if mode not in ("lexical", "semantic", "hybrid"):
        raise ValidationError("mode must be 'lexical', 'semantic', or 'hybrid'")
    if isinstance(semantic_weight, bool) or not isinstance(semantic_weight, (int, float)):
        raise ValidationError("semantic_weight must be a finite number between 0.0 and 1.0")
    weight = float(semantic_weight)
    if not math.isfinite(weight) or not (0.0 <= weight <= 1.0):
        raise ValidationError("semantic_weight must be a finite number between 0.0 and 1.0")
    score_floor = None
    if min_score is not None:
        if isinstance(min_score, bool) or not isinstance(min_score, (int, float)):
            raise ValidationError("min_score must be None or a finite number")
        score_floor = float(min_score)
        if not math.isfinite(score_floor):
            raise ValidationError("min_score must be None or a finite number")
    return mode, weight, score_floor
