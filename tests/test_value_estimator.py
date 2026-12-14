import pytest

from src.evaluators.value import _features, estimate_value


def test_extract_features_empty():
    features = _features("")
    assert isinstance(features, dict)
    assert "length" in features
    assert "structure" in features
    assert "format" in features
    assert "robustness" in features
    assert "diversity" in features
    assert "completeness" in features
    # An empty text should have 0.0 completeness, structures, format
    assert features["completeness"] == 0.0
    assert features["structure"] == 0.0
    assert features["format"] == 0.0

def test_extract_features_sweet_spot_length():
    # Sweet spot is 3000 chars. Length score should be 1.0.
    text = "x" * 3000
    features = _features(text)
    assert pytest.approx(features["length"]) == 1.0

def test_extract_features_very_short():
    # Very short should have lower length score
    features_short = _features("short")
    # 500 is min clamp. 1.0 - abs(500 - 3000)/3000 = 1.0 - 2500/3000 = 1.0 - 0.833 = 0.166
    assert features_short["length"] < 0.2

def test_extract_features_rich_formatting():
    rich_text = """# Header 1
## Header 2
This is some **bold text**.
- List item 1
- List item 2
```python
print("Hello")
```
This is a detailed example.
Never do anti-patterns.
"""
    features = _features(rich_text)
    # Check that it extracted completeness features (has examples, has antipatterns)
    assert features["completeness"] == 1.0
    assert features["structure"] > 0.0
    assert features["format"] > 0.0

def test_value_estimator_estimate_bounds():
    # Estimate should always return a float between 0.0 and 1.0
    text = "Some random instruction text."
    val = estimate_value(text)
    assert 0.0 <= val <= 1.0
