# Third-party notices and exceptions

TrafficTwin Studio is licensed under the [Apache License 2.0](LICENSE). That licence covers the project's own source code, tests, scripts, hand-written synthetic scenarios and product documentation.

The material below is distributed with the project but is **not** covered by the Apache License. Each item keeps the terms shown.

| Material | Location | Terms |
| --- | --- | --- |
| Results generated with Eclipse SUMO from its official `tools/game/square` scenario | `src/traffictwin/resources/examples/sumo/tripinfo.xml` and `summary.xml`; `tests/fixtures/sumo/square_public/` | Eclipse Public License 2.0, with the GPL-2.0-or-later secondary licence option. The files keep their generated notices. See the [fixture note](src/traffictwin/resources/examples/sumo/README.md). |
| Administrative boundaries from the Office for National Statistics | `src/traffictwin/integration/manchester/boundary_data/` | Open Government Licence v3.0. Source: Office for National Statistics licensed under the Open Government Licence v.3.0. Contains OS data © Crown copyright and database right 2025. |
| Sample responses from the Department for Transport, Transport for Greater Manchester and National Highways | `tests/fixtures/manchester/dft/`, `tests/fixtures/manchester/tfgm/`, `tests/fixtures/manchester/webtris/`, and the public-source records in `docs/integration/evidence/` | Open Government Licence v3.0. Contains public sector information licensed under the Open Government Licence v3.0. Contains Transport for Greater Manchester data. Contains OS data © Crown copyright and database right 2026. Each fixture folder records its own source and attribution. |

The installed Manchester reference bundle contains a subset of the public-source records above. Their attribution and terms apply in the wheel too.

## Distribution metadata

The [distribution licence expression](https://packaging.python.org/en/latest/specifications/core-metadata/#license-expression)
is `Apache-2.0 AND (EPL-2.0 OR GPL-2.0-or-later) AND OGL-UK-3.0`. The terms apply to their respective components in the table above.
The citation, About page and release information describe the project's own software as Apache-2.0.
The SUMO XML files retain their original SPDX identifier, including the conditions on
the secondary licence. The [OGL identifier](https://spdx.org/licenses/OGL-UK-3.0.html)
covers the included public records and boundaries.

City inputs downloaded on request remain outside the distribution. Each download
includes the source repository's licence and a file inventory. Review any separate
dataset terms at the source before reuse.

## Historical material

The preservation tag `archive/with-producer-material-2026-12-17` retains the original research packages, attribution, citation requirements and permissions. Consult the notices at that revision before using historical material. No additional licence is granted for those files. Draft participant materials remain copyright the author, all rights reserved.

Dependencies keep their respective licences. The optional development dependency `sumolib` uses Eclipse Public License 2.0 with the GPL-2.0-or-later secondary licence option.

If you use TrafficTwin Studio in research, please cite it with [CITATION.cff](CITATION.cff).
