"""Handwritten XML for interface tests. These are not simulator outputs."""

NETWORK = (
    b'<net><edge id="square"><lane id="L0" length="400"'
    b' shape="-50,-50 50,-50 50,50 -50,50 -50,-50"/></edge>'
    b'<edge id="diag"><lane id="L1" length="100" shape="-50,0 0,0 50,0"/></edge></net>'
)
POSITIONS = b"""<fcd-export><timestep time="0.5">
<vehicle id="blue" x="6" y="-50" speed="13.4" pos="56" lane="L0"/>
</timestep><timestep time="2">
<vehicle id="gold" x="50" y="14" speed="8" pos="164" lane="L0"/>
<vehicle id="blue" x="26" y="-50" speed="12.7" pos="76" lane="L0"/>
<vehicle id="red" x="10" y="0" speed="14" pos="60" lane="L1"/>
<vehicle id="white" x="-50" y="-16" speed="1.5" pos="366" lane="L0"/>
</timestep><timestep time="3.75">
<vehicle id="red" x="30" y="0" speed="11" pos="80" lane="L1"/>
</timestep><timestep time="5"></timestep></fcd-export>"""
