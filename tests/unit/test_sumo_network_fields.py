"""Bounded network metadata used by local mobility preparation and coupling."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from defusedxml import ElementTree

from traffictwin.env.sumo_inputs import _stage_xml


def test_turn_restrictions_survive_staging(tmp_path: Path) -> None:
    network = tmp_path / "network.xml"
    network.write_text(
        '<net checkLaneFoesAll="1">'
        '<junction id="j" rightOfWay="edgePriority"/>'
        '<connection from="west" to="north" visibility="7.50" keepClear="0" uncontrolled="1"/>'
        '<prohibition prohibitor="west-&gt;north" prohibited="east[0]-&gt;south"/>'
        "</net>"
    )
    staged = tmp_path / "staged.xml"
    assert _stage_xml(network, staged, "net") == hashlib.sha256(network.read_bytes()).hexdigest()
    original = ElementTree.parse(network).getroot()
    projected = ElementTree.parse(staged).getroot()
    assert original is not None and projected is not None
    assert [(e.tag, e.attrib) for e in projected.iter()] == [
        (e.tag, e.attrib) for e in original.iter()
    ]


@pytest.mark.parametrize(
    "xml",
    [
        '<net checkLaneFoesAll="&#36;{flag}"/>',
        '<net><junction rightOfWay="file.xml"/></net>',
        '<net><connection visibility="NaN"/></net>',
        '<net><connection keepClear="3"/></net>',
        '<net><connection uncontrolled="output.txt"/></net>',
        '<net><prohibition prohibitor="a-&gt;b"/></net>',
        '<net><prohibition prohibitor="a" prohibited="b"/></net>',
        '<net><prohibition prohibitor="a-&gt;b" prohibited="b-&gt;a" file="turns.xml"/></net>',
        '<net><junction><prohibition prohibitor="a-&gt;b" prohibited="x-&gt;y"/></junction></net>',
        '<net><prohibition prohibitor="a-&gt;b" prohibited="x-&gt;y"><edge/></prohibition></net>',
        '<net><edge visibility="4"/></net>',
        '<routes><vehicle checkLaneFoesAll="1"/></routes>',
        '<routes><prohibition prohibitor="a-&gt;b" prohibited="x-&gt;y"/></routes>',
    ],
)
def test_network_fields_are_bounded_and_element_specific(tmp_path: Path, xml: str) -> None:
    raw = tmp_path / "input.xml"
    raw.write_text(xml)
    root = "net" if xml.startswith("<net") else "routes"
    with pytest.raises(ValueError):
        _stage_xml(raw, tmp_path / "staged.xml", root)
