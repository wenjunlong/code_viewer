# Python acceptance fixture

This compact repository exercises the supported V1 Python path:

- FastAPI route declaration;
- a route-to-service-to-repository call chain;
- SQLAlchemy 2 declarative mapping to `business.refund`;
- conservative read and write usage discovery; and
- source evidence for every declared fact.

`dynamic_access.py` deliberately uses `getattr` and an interpolated table identifier. The analyzer
must report that boundary as unresolved instead of guessing a model or table.
