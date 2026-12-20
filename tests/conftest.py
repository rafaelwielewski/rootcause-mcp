from faker import Faker
from pytest import fixture


@fixture
def faker() -> Faker:
    instance = Faker()
    instance.seed_instance(42)
    return instance
