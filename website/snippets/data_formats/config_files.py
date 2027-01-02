from datetime import UTC, datetime

from pyfect.encoding import ini, toml, yaml
from pyfect.result import Err, Ok

# TOML: a Result. A date-time with an offset becomes a UTC datetime.
match toml.parse(
    """
title = "shop"

[server]
port = 8080
started = 1979-05-27T07:32:00-08:00

[[products]]
name = "hammer"

[[products]]
name = "nail"
"""
):
    case Ok(config):
        print(config["server"]["port"], [p["name"] for p in config["products"]])
        assert config["server"]["started"] == datetime(1979, 5, 27, 15, 32, tzinfo=UTC)
    case Err(error):
        raise AssertionError(error)

match toml.parse("a = 1\na = 2"):
    case Err(error):
        print(error.message)
    case Ok():
        raise AssertionError("a key defined twice")

# YAML: a Result too. Merge keys copy a mapping; the mapping's own keys win.
match yaml.parse(
    """
base: &base
  retries: 3
  timeout: 5
prod:
  <<: *base
  timeout: 30
"""
):
    case Ok(settings):
        print(settings)
    case Err(error):
        raise AssertionError(error)

match yaml.parse("owner: @platform"):
    case Err(error):
        print("invalid YAML:", error.message)
    case Ok():
        raise AssertionError("text starting with '@' needs quotes")

# A stream of documents: parse_all returns a Result with one value per document.
match yaml.parse_all("name: api\nreplicas: 2\n---\nname: worker\nreplicas: 1\n"):
    case Ok(documents):
        print(documents)
    case Err(error):
        raise AssertionError(error)

# stringify quotes a string parse would read as another type.
match yaml.stringify({"version": "1.0", "debug": False, "hosts": ["a", "b"]}):
    case Ok(text):
        print(text, end="")
        assert yaml.parse(text) == Ok({"version": "1.0", "debug": False, "hosts": ["a", "b"]})
    case Err(error):
        raise AssertionError(error)

# INI: never fails. Quotes are removed before true / false / null are read.
parsed = ini.parse('debug = true\nname = "true"\n[db.main]\nhost = localhost\nflag')
print(parsed)
assert parsed["name"] is True  # the string "true" can't be written
