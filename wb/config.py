from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
OUT = ROOT / "output"
LOGS = ROOT / "logs"
DB = DATA / "wb.sqlite"

UNIVERSE_FS = "b:BK0500"          # 东财板块：沪深300 成分
UNIVERSE_NAME = "沪深300成分"
INDEX_SYMBOL = "sh000300"          # 基准：沪深300指数
INDEX_NAME = "沪深300"

KLINE_BARS = 320                   # 每只股票保留的日K数量（前复权）
NEWS_PAGE_SIZE = 40                # 每只股票每次抓取的新闻条数
ANN_PAGE_SIZE = 25                 # 每只股票每次抓取的公告条数
MAX_WORKERS = 8
MIN_BARS = 65                      # 至少 65 根K线才参与评分
MIN_AMOUNT = 5e7                   # 当日成交额下限（元），过滤流动性极差

SHORT_HOLD = 20                    # 事件驱动组合持有交易日数（2025 回测持有期网格最优）
LONG_HOLD = 20                     # 趋势+事件组合持有交易日数（2025 回测持有期网格最优）
TOP_N_SHORT = 10
TOP_N_LONG = 10
OVERLAP_RANK = 60                  # 双高分交集：两个维度都进前 60 名

# 新闻分来源：S_short 的 news5/news20 只用公告事件；S_long 的 news60 用公告 + 清洗后资讯（见 wb/score.news_scores）
W_SHORT = {"news5": 0.50, "news20": 0.10, "mom5": 0.25, "mom20": 0.15}
W_LONG = {"news60": 0.40, "mom60": 0.25, "trend60": 0.20, "vol20": -0.15}

DECAY5, DECAY20, DECAY60 = 0.78, 0.92, 0.96
EVENT_LOOKBACK = 60                # 事件回看交易日数

FEISHU_ENV = Path.home() / ".workbuddy" / "secrets" / "feishu.env"
