# Public SUMO city inputs

Run `traffictwin city list` offline to see the download sizes and pinned licence
links. Only `fetch` contacts GitHub. TrafficTwin ships no city data and runs no
downloaded code, SUMO configuration or simulation.

| ID | Upstream selection | Repository licence reported by GitHub |
| --- | --- | --- |
| `dlr` | [DLR Bologna Acosta](https://github.com/DLR-TS/sumo-scenarios/tree/79d2e1837a9683617393c69aaf754c6bc812e3f8/bologna/acosta) network, main routes and vehicle types | EPL-2.0 |
| `lust` | [LuST](https://github.com/lcodeca/LuSTScenario/tree/5edb7ecb9ad196c39172b6eb95d19ed789f4b1a6/scenario) network, DUA local route set 0 and vehicle types | MIT |
| `most` | [MoST](https://github.com/lcodeca/MoSTScenario/tree/b29b2f65f1096a9c69a601ec62a724815cb4a43f/scenario/in) network, commercial routes, vehicle types and parking | GPL-3.0 |
| `intas` | [InTAS](https://github.com/silaslobo/InTAS/tree/0f7951ba01dda8483f0a852f2c3e4ff0d8a1c0ee/scenario) network and route file 001 | GPL-3.0 |

Review the pinned licence and upstream notices, including any separate terms
for map or demand data, before use or redistribution. Each selection includes
the repository licence. These subsets omit parts of the upstream scenarios.
They provide simulation inputs only. TrafficTwin makes no new calibration,
live traffic, ground truth or research result claim.

## Verify the small Bologna example

Choose a trusted, existing parent outside the checkout. The final directory
must be new. Avoid symlink parents and `..` components. With network access,
the following requests 2,003,054 bytes of inputs and checks the four local Git
blob IDs independently using Git in a SHA-1 environment.

```sh
traffictwin city fetch dlr --output "$HOME/acosta-inputs" &&
cd "$HOME/acosta-inputs" &&
git hash-object --no-filters LICENSE acosta.rou.xml acosta_buslanes.net.xml acosta_vtypes.add.xml
```

Expected IDs in command order

```text
d3087e4c54047062ddcc0b6ecd606711bb246ab8
1c22351ccac09feac59593aadc9f21b064580de6
136434153cb9086a4dfa30b1141fc4c4f54d802f
fa79f626175b1fbf96b3972a5f2a60e815086574
```

Fetch uses direct HTTPS to `raw.githubusercontent.com` without credentials
or redirects. It checks each size and Git blob SHA-1 against the built-in
tree pins while streaming. The separate SHA-256 values in `scenario-card.json`
are computed locally for later comparisons. The card also records the exact
revision, original file URLs, local names and licence link. Keep it alongside
the inputs. Discard incomplete downloads after an abrupt shutdown and choose
a fresh destination for retries.

## Prepare a local scenario

Inspect the XML and its licence before use. For the pinned Acosta subset,
keep these three files together. Supply the paths relative to the directory
where you saved the original downloads.

| Argument to `traffictwin bench prepare-sumo` | Input |
| --- | --- |
| `--net` | `acosta_buslanes.net.xml` |
| `--routes` | `acosta.rou.xml` |
| `--vehicle-types` | `acosta_vtypes.add.xml` |

The Acosta type file uses a `<routes>` root with two vehicle type distributions
and one standalone type. TrafficTwin reads these before demand, keeps the
source files unchanged and records each SHA-256 digest in `provenance.json`.
The [local input guide](bring_mobility.md) describes the required source and
terms labels, the time window and the permitted XML elements.

The three pinned files passed static XML validation, including the vehicle
type references and turn restrictions. Execution tests used the bundled
synthetic square only. No Acosta simulation or calibration was performed.

Check for unresolved references and version-specific warnings before relying
on any subset. Use the linked upstream tree for context. Fetching verifies
file identity only and does not establish that a given SUMO release or local
importer supports every route feature.
