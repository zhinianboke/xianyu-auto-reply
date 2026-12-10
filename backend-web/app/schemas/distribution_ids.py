"""分销卡券及对接记录的数据库编号范围。"""

from typing import Annotated

from pydantic import Field

MAX_DISTRIBUTION_ID = (1 << 63) - 1
DistributionId = Annotated[int, Field(ge=1, le=MAX_DISTRIBUTION_ID)]
