class ServiceError(Exception):
    """业务上走不通的情况（例如题目没通过核验）。信息会直接展示给用户。"""


class Rejected(ServiceError):
    """把关不放行：模型的提议越过了不能改写的底线（例如题目缺题干或答案）。"""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason
