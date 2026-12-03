"""
向量化模型：把一句文字变成一串数字（向量）。
意思相近的文字，变出来的数字串距离也近 —— 向量库就是靠这个找"相关内容"的。
"""
import os

# 国内直连 HuggingFace 经常卡住，默认走镜像（已设置过环境变量则不覆盖）
os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")

from langchain_core.embeddings import Embeddings  # noqa: E402

# 一个很小的中文向量化模型：第一次用会自动下载（约 95MB），之后走本地缓存
MODEL_NAME = "BAAI/bge-small-zh-v1.5"


class FastembedEmbeddings(Embeddings):
    """把 fastembed 包一层，变成 LangChain 认识的 Embeddings 格式。
    LangChain 只要求两个方法：embed_documents（一批文字）和 embed_query（一句查询）。"""

    def __init__(self, model_name: str = MODEL_NAME):
        self.model_name = model_name
        self._model = None  # 先不加载：第一次真正要向量化时才读模型，启动 main.py 时不用干等

    @property
    def model(self):
        """懒加载：第一次访问时才导入 fastembed 并把模型读进内存（约 3 秒），之后再访问直接复用"""
        if self._model is None:
            from fastembed import TextEmbedding  # 放在函数里导入，启动时就不会顺带加载它带来的一堆依赖
            self._model = TextEmbedding(model_name=self.model_name)
        return self._model

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        # fastembed 吐出的是 numpy 数组，这里转成普通 float 列表，方便存成 JSON
        return [[float(x) for x in vec] for vec in self.model.embed(texts)]

    def embed_query(self, text: str) -> list[float]:
        return self.embed_documents([text])[0]


# 全项目共用这一个实例（模型只加载一次，不要每调一次工具就重新加载）
embeddings = FastembedEmbeddings()
