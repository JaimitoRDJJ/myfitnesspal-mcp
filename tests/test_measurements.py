import datetime

from myfitnesspal_mcp import measurements

TODAY = datetime.date(2026, 7, 8)


def test_set_weight_posts_v2_items(client, make_response):
    client.session.route(
        "GET", "types=Weight", make_response(json_data={"items": [], "has_more": False})
    )
    client.session.route(
        "POST",
        "v2/measurements",
        make_response(
            status_code=200,
            json_data={
                "items": [
                    {
                        "type": "Weight",
                        "value": 175.0,
                        "date": "2026-07-08",
                        "unit": "pounds",
                    }
                ]
            },
        ),
    )
    result = measurements.set_weight(client, TODAY, 175.0)
    assert result == {"day": "2026-07-08", "weight": 175.0, "unit": "pounds"}
    method, url, kwargs = client.session.calls[-1]
    assert "v2/measurements" in url
    assert kwargs["json"] == {
        "items": [{"type": "Weight", "value": 175.0, "date": "2026-07-08"}]
    }


def weights_page(*days, has_more=False):
    return {
        "items": [
            {"type": "Weight", "date": day, "value": value} for day, value in days
        ],
        "has_more": has_more,
    }


def test_weight_history_reads_every_page_of_the_range(client, make_response):
    first = weights_page(("2026-07-05", 80.9), ("2026-07-04", None), has_more=True)
    client.session.route("GET", "offset=0", make_response(json_data=first))
    client.session.route(
        "GET",
        "offset=2",
        make_response(json_data=weights_page(("2026-06-28", 81.6), ("2026-06-01", 83))),
    )
    history = measurements.weight_history(
        client, datetime.date(2026, 6, 10), until=datetime.date(2026, 7, 6)
    )
    assert history == {
        datetime.date(2026, 7, 5): 80.9,
        datetime.date(2026, 6, 28): 81.6,
    }
    urls = [url for _, url, _ in client.session.calls]
    assert len(urls) == 2
    assert "v2/measurements?types=Weight&from=2026-06-10&to=2026-07-06" in urls[0]


def test_weight_history_stops_on_an_empty_page(client, make_response):
    client.session.route(
        "GET", "v2/measurements", make_response(json_data=weights_page(has_more=True))
    )
    assert measurements.weight_history(client, datetime.date(2026, 1, 1), TODAY) == {}
    assert len(client.session.calls) == 1


def test_logging_a_weight_again_replaces_it(client, make_response, monkeypatch):
    logged = {"id": "w1", "type": "Weight", "date": "2026-07-08", "value": 190.0}
    client.session.route(
        "GET", "types=Weight", make_response(json_data={"items": [logged]})
    )
    client.session.route(
        "POST",
        "v2/measurements",
        make_response(json_data={"items": [{**logged, "value": 189.0}]}),
    )
    deleted = []

    def delete(url, **kwargs):
        deleted.append(url)
        return make_response(status_code=204)

    monkeypatch.setattr(client.session, "delete", delete, raising=False)
    assert measurements.set_weight(client, TODAY, 189.0)["weight"] == 189.0
    assert len(deleted) == 1 and deleted[0].endswith("measurements/w1")
