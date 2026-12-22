from pydantic import BaseModel, ValidationError

from bridle_sdk import PaymentResult, X402Payment


def test_payment_result_is_pydantic_and_model_dump_is_backward_serializable():
    result = PaymentResult(
        status="approved",
        transaction_id="t1",
        destination="GDEST",
        amount="5",
        token="native",
        ignored_future_field="ok",
    )

    assert isinstance(result, BaseModel)
    assert result.status == "approved"
    assert result.model_dump()["transaction_id"] == "t1"


def test_payment_result_validates_field_types():
    try:
        PaymentResult(status="approved", transaction_id="t1", destination="GDEST", amount="5", token="native", spent_today="bad")
    except ValidationError:
        pass
    else:
        raise AssertionError("invalid spent_today should fail Pydantic validation")


def test_x402_payment_is_pydantic():
    payment = X402Payment(requirement={"amount": "5"}, transaction_id="t1")
    assert isinstance(payment, BaseModel)
    assert payment.model_dump()["transaction_id"] == "t1"
