class ServiceError(Exception):
    """业务上走不通的情况（例如题目没通过核验）。信息会直接展示给用户。"""
