from scripts.check_hygiene import inspect_file


def test_source_budgets():
    name = "src/demo.py"
    key = name + ":example"
    source = b"def example():\n" + b"    pass\n" * 100
    assert list(inspect_file(name, source, {}))
    assert not list(inspect_file(name, source, {key: 101}))
    assert list(inspect_file(name, source + b"    pass\n", {key: 101}))
    assert list(inspect_file(name, source + b"    pass\n" * 100, {key: 300}))
    assert list(inspect_file(name, b"\n" * 1001, {}))


def test_text_encoding():
    for data in (b"\xef\xbb\xbf# Header", b"# Header\r\n"):
        assert list(inspect_file("docs/example.md", data, {}))
