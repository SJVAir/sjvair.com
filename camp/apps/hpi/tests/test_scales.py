from camp.apps.hpi.fields import FIELDS_BY_ID, HPI_FIELDS
from camp.apps.hpi.scales import SOURCE, get_hpi_outline_scale, get_hpi_scale, get_hpi_scales


def test_one_scale_per_field_with_matching_id_and_label():
    scales = get_hpi_scales()
    assert list(scales) == [f.id for f in HPI_FIELDS]
    assert all(s.id == k and s.label == FIELDS_BY_ID[k].label for k, s in scales.items())


def test_percentile_template():
    s = get_hpi_scale(FIELDS_BY_ID['hpi-pm25'])
    assert s.units == 'percentile' and s.kind == 'range'
    assert s.source == SOURCE
    assert [l.key for l in s.levels] == ['0-20', '20-40', '40-60', '60-80', '80-100']
    assert [l.color for l in s.levels] == ['#ffffcc', '#a1dab4', '#41b6c4', '#2c7fb8', '#253494']
    assert [(l.min, l.max) for l in s.levels] == [(0, 0.2), (0.2, 0.4), (0.4, 0.6), (0.6, 0.8), (0.8, None)]
    assert all(l.tier is None for l in s.levels)
    assert s.levels[0].label == 'Healthier than 0–20% of California tracts'
    assert s.levels[4].label == 'Healthier than 80–100% of California tracts'


def test_share_and_population_templates():
    share = get_hpi_scale(FIELDS_BY_ID['hpi-white'])
    assert share.units == '%' and share.levels[-1].max is None
    assert [l.color for l in share.levels] == ['#f2f0f7', '#cbc9e2', '#9e9ac8', '#756bb1', '#54278f']
    assert share.levels[0].label == '0–20% of residents'
    pop = get_hpi_scale(FIELDS_BY_ID['hpi-population'])
    assert pop.units == 'people'
    assert [l.key for l in pop.levels] == ['0-2500', '2500-4000', '4000-5500', '5500-7000', '7000+']
    assert [(l.min, l.max) for l in pop.levels][-1] == (7000, None)
    assert [l.label for l in pop.levels] == [
        'Under 2,500 people', '2,500–4,000 people', '4,000–5,500 people',
        '5,500–7,000 people', '7,000 or more people',
    ]


def test_levels_contiguous():
    for s in get_hpi_scales().values():
        for a, b in zip(s.levels, s.levels[1:]):
            assert a.max == b.min
        assert s.levels[-1].max is None


def test_outline_scale_is_one_level_for_least_healthy():
    s = get_hpi_outline_scale()
    assert s.id == 'hpi-outline' and s.kind == 'category' and s.units == ''
    assert s.source == SOURCE
    assert len(s.levels) == 1
    level = s.levels[0]
    assert (level.key, level.color, level.tier, level.value, level.opacity) == (
        'least-healthy', '#dd3497', None, 1, 0
    )
    assert str(level.label) == str(s.label) == 'Least healthy 25% of California tracts'
    assert 'hpi-outline' not in get_hpi_scales()
