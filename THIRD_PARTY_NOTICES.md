# Third-party notices and exceptions

TrafficTwin Studio is licensed under the [Apache License 2.0](LICENSE). That licence covers the project's own source code, tests, scripts, hand-written synthetic scenarios and product documentation.

The material below is distributed with the project but is **not** covered by the Apache License. Each item keeps the terms shown.

| Material | Location | Terms |
| --- | --- | --- |
| Results generated with Eclipse SUMO from its official `tools/game/square` scenario | `src/traffictwin/resources/examples/sumo/tripinfo.xml` and `summary.xml`; `tests/fixtures/sumo/square_public/` | Eclipse Public License 2.0, with the GPL-2.0-or-later secondary licence option. The files keep their generated notices. See the [fixture note](src/traffictwin/resources/examples/sumo/README.md). |
| Administrative boundaries from the Office for National Statistics | `src/traffictwin/integration/manchester/boundary_data/` | Open Government Licence v3.0. Source: Office for National Statistics licensed under the Open Government Licence v.3.0. Contains OS data © Crown copyright and database right 2025. |
| Sample responses from the Department for Transport, Transport for Greater Manchester and National Highways | `tests/fixtures/manchester/dft/`, `tests/fixtures/manchester/tfgm/`, `tests/fixtures/manchester/webtris/` | Open Government Licence v3.0. Contains public sector information licensed under the Open Government Licence v3.0. |
| Source code copied or adapted from the external `vec_env` repository (for example `vec_jax.py`, `eval_sumo_stage1_mc.py` and the research evaluators built on them), and research evidence derived from `vec_env` and the `tos-data` package | `docs/evaluation/`, `docs/research/`, `docs/dissertation/`, `docs/integration/evidence/`, `src/traffictwin/resources/research/`, `src/traffictwin/resources/studio_records.zip`, `docs/reference/generated/vec_end_to_end_research_artifact.zip`, `docs/reference/generated/vec_dissertation_pack/` | Kept with the producer's permission, on condition of citation. No licence is granted for this material. See the [citation requirements](docs/producer_citation_requirements.md) and the [publication policy](docs/integration/randy_publication_policy.md). |
| Dissertation, presentations and correspondence | `docs/dissertation/`, `docs/dissertation_appendices/`, `docs/presentations/`, `docs/correspondence/`, and files in `docs/` whose names begin with `dissertation_` | Copyright the author. All rights reserved. |

Software that TrafficTwin installs as a dependency is not redistributed here. Each dependency keeps its own licence. The optional `sumolib` package is licensed under the Eclipse Public License 2.0.

If you use TrafficTwin Studio in research, please cite it with [CITATION.cff](CITATION.cff).
