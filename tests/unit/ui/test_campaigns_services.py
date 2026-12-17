import pytest

from traffictwin.ui.campaigns_csv import MAX_CHARS, MAX_ROWS
from traffictwin.ui.campaigns_services import EXAMPLE, HEADER, parse_campaign


def test_order_counts_and_missing_usage() -> None:
    campaign = parse_campaign(EXAMPLE + "trial,baseline,b3,reused,0,0\n")
    assert campaign.name == "trial"
    assert [row.run for row in campaign.runs] == ["b1", "b2", "a1", "a2", "b3"]
    assert campaign.summaries() == [
        {"Variant": "baseline", "Runs": 3, "completed": 1, "failed": 1, "skipped": 0, "reused": 1},
        {"Variant": "alternate", "Runs": 2, "completed": 1, "failed": 0, "skipped": 1, "reused": 0},
    ]
    assert campaign.elapsed_s is None
    assert campaign.output_bytes is None


def test_zero_is_recorded_and_missingness_is_independent() -> None:
    campaign = parse_campaign(EXAMPLE.replace("skipped,,", "skipped,0,0"))
    assert campaign.elapsed_s == 25.5
    assert campaign.output_bytes == 2064
    partial = parse_campaign(EXAMPLE.replace("skipped,,", "skipped,,0"))
    assert partial.elapsed_s is None
    assert partial.output_bytes == 2064


@pytest.mark.parametrize(
    "text",
    [
        "",
        HEADER,
        "{}",
        "record.csv",
        HEADER + '\n"unfinished',
        EXAMPLE + "trial,other,b1,failed,1,2",
        EXAMPLE + "other,x,r,failed,1,2",
        EXAMPLE + "trial,x,r,unknown,1,2",
        EXAMPLE + "trial,x,r,completed,NaN,2",
        EXAMPLE + "trial,x,r,failed,-1,2",
        EXAMPLE + "trial,x,r,failed,0,1.2",
        EXAMPLE + "trial,,r,failed,0,1",
        EXAMPLE + "trial,x,r,completed,1,2,extra",
        EXAMPLE + "trial,x,r,completed",
    ],
)
def test_invalid_campaign_rejected_in_full(text: str) -> None:
    with pytest.raises(ValueError):
        parse_campaign(text)


def test_row_bound() -> None:
    with pytest.raises(ValueError, match="characters"):
        parse_campaign("a" * (MAX_CHARS + 1))
    text = HEADER + "".join(f"\nc,v,r{i},completed,0,0" for i in range(MAX_ROWS + 1))
    with pytest.raises(ValueError, match="10,000"):
        parse_campaign(text)
