from email_extractor.services.nlp.pipeline import extract


def test_labeled_lane_weight_equipment_and_offsets():
    body = "Please quote this load. Pickup: Chicago, IL Delivery: Atlanta, GA\nWeight: 18,500 lbs\nEquipment: dry van"
    result = extract("Rate request", body)
    fields = result["fields"]
    assert fields["pickup_location"]["value"] == "Chicago, IL"
    assert fields["delivery_location"]["value"] == "Atlanta, GA"
    assert fields["weight_value"]["value"] == 18500
    assert fields["weight_unit"]["value"] == "lb"
    assert fields["equipment"]["value"] == "dry van"
    for field in fields.values():
        for evidence in field["evidence"]:
            assert body[evidence["start_char"]:evidence["end_char"]] == evidence["quote"]


def test_office_city_not_extracted_as_lane_origin():
    body = "Our Dallas office needs a quote for a load from Chicago to Atlanta."
    result = extract("Quote request", body)
    assert result["fields"]["pickup_location"]["value"] == "Chicago"
    assert result["fields"]["delivery_location"]["value"] == "Atlanta"


def test_negated_and_alternative_equipment_are_reviewed():
    negated = extract("", "Need a truck, no reefer; dry van requested.")
    assert negated["fields"]["equipment"]["value"] == "dry van"
    assert "negated_equipment_mention" in negated["issues"]
    alternatives = extract("", "Please quote a load, dry van or reefer.")
    assert alternatives["fields"]["equipment"]["status"] == "ambiguous"
    assert "alternative_equipment" in alternatives["issues"]
