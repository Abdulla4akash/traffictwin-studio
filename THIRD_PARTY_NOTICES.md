# Third-party notices and exceptions

TrafficTwin Studio is licensed under the [Apache License 2.0](LICENSE). That licence covers the project's own source code, tests, scripts, hand-written synthetic scenarios and product documentation.

The material below is distributed with the project but is **not** covered by the Apache License. Each item keeps the terms shown.

| Material | Location | Terms |
| --- | --- | --- |
| Results generated with Eclipse SUMO from its official `tools/game/square` scenario | `src/traffictwin/resources/examples/sumo/tripinfo.xml` and `summary.xml`; `tests/fixtures/sumo/square_public/` | Eclipse Public License 2.0, with the GPL-2.0-or-later secondary licence option. The files keep their generated notices. See the [fixture note](src/traffictwin/resources/examples/sumo/README.md). |
| Administrative boundaries from the Office for National Statistics | `src/traffictwin/integration/manchester/boundary_data/` | Open Government Licence v3.0. Source: Office for National Statistics licensed under the Open Government Licence v.3.0. Contains OS data © Crown copyright and database right 2025. |
| Sample responses from the Department for Transport, Transport for Greater Manchester and National Highways | `tests/fixtures/manchester/dft/`, `tests/fixtures/manchester/tfgm/`, `tests/fixtures/manchester/webtris/`, and the public-source records in `docs/integration/evidence/` | Open Government Licence v3.0. Contains public sector information licensed under the Open Government Licence v3.0. Contains Transport for Greater Manchester data. Contains OS data © Crown copyright and database right 2026. Each fixture folder records its own source and attribution. |
| Source code copied or adapted from the external `vec_env` repository (for example `vec_jax.py`, `eval_sumo_stage1_mc.py` and the research evaluators built on them), and research evidence derived from `vec_env` and the `tos-data` package | `docs/evaluation/`, `docs/research/`, `docs/dissertation/`, `docs/integration/evidence/`, `src/traffictwin/resources/research/`, `src/traffictwin/resources/studio_records.zip`, `docs/closure/v08_alignment/`, every file and folder in `docs/reference/generated/` whose name begins with `vec_`, and the producer source lines quoted in `gpu/real_bcap/prepare_source.py` | Kept with the producer's permission, on condition of citation. No licence is granted for this material. See the [citation requirements](docs/producer_citation_requirements.md) and the [publication policy](docs/integration/randy_publication_policy.md). |
| Dissertation, presentations and correspondence | `docs/dissertation/`, `docs/dissertation_appendices/`, `docs/presentations/`, `docs/correspondence/`, the draft emails in `docs/closure/v08_alignment/`, and files in `docs/` whose names begin with `dissertation_` | Copyright the author. All rights reserved. |

The list of locations is a guide, not a limit. Any other file in this repository that reproduces source code, traces, model checkpoints or results from `vec_env` or `tos-data`, or data from the public bodies named above, keeps the terms in its row even if its location is not listed.

Some dated records in this repository say that no project licence had been selected. They describe the project on their own date and are kept unchanged. The frozen VEC-12 research artefact is one of them.

The installable package also contains some of the material above. Locations in this file are relative to the source repository.

Software that TrafficTwin installs as a dependency is not redistributed here. Each dependency keeps its own licence. The optional `sumolib` package is licensed under the Eclipse Public License 2.0, with the GPL-2.0-or-later secondary licence option.

If you use TrafficTwin Studio in research, please cite it with [CITATION.cff](CITATION.cff).
