## Summary

<!-- What changed and why? -->

## Type of change

- [ ] Bug fix
- [ ] Feature
- [ ] Documentation
- [ ] Tests or CI
- [ ] Chore

## Testing

<!-- Commands run and results. Mention if QGIS integration tests were skipped. -->

## Checklist

- [ ] `ruff check src scripts tests qgis_desktop_plugin`
- [ ] `python scripts/check_hygiene.py`
- [ ] `python -m pytest -m "not integration"`
- [ ] QGIS integration tests run locally when the change touches worker behavior
- [ ] README / README_zh / docs updated when user-facing behavior changes
