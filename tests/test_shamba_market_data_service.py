from backend.jumuiya.biashara.intelligence.services.market_data_service import parse_kamis


def test_kamis_parser_preserves_official_observation_fields_and_embedded_unit():
    html = """
    <table>
      <tr>
        <th>Commodity</th><th>Description</th><th>Grade</th><th>Sex</th>
        <th>Market</th><th>Wholesale</th><th>Retail</th>
        <th>Supply Volume</th><th>County</th><th>Date</th>
      </tr>
      <tr>
        <td>Maize</td><td>Dry white maize</td><td>Grade 1</td><td>-</td>
        <td>Kongowea</td><td>4,200.00/90 Kg</td><td>58.00/Kg</td>
        <td>1200</td><td>Mombasa</td><td>2026-12-10</td>
      </tr>
    </table>
    """

    observations = parse_kamis(html)

    assert len(observations) == 1
    observation = observations[0]
    assert observation["commodity"] == "Maize"
    assert observation["market"] == "Kongowea"
    assert observation["county"] == "Mombasa"
    assert observation["grade"] == "Grade 1"
    assert observation["wholesale_price"] == 4200.0
    assert observation["retail_price"] == 58.0
    assert observation["unit"] == "Kg"
    assert observation["currency"] == "KES"
    assert observation["observed_date"] == "2026-12-10"
