import os
from abc import ABC, abstractmethod
from typing import Any, List, Optional, Union

from bonita.utils.filehelper import is_same_or_inside


class torrent_info:
    id: Union[int, str]
    name: str
    hash: str
    downloadDir: str
    error: int
    errorString: str


class BaseDownloadClient(ABC):
    """下载客户端公共接口。路径映射和按名称/路径查找与具体客户端无关。"""

    def __init__(self):
        self.source_path = ""
        self.dest_path = ""

    @abstractmethod
    def initialize(
        self,
        url: str,
        username: str,
        password: str,
        source_path: str = "",
        dest_path: str = "",
    ) -> bool:
        """使用连接参数初始化客户端。"""
        pass

    @abstractmethod
    def login(self) -> Optional[Any]:
        """登录客户端，成功时返回会话，失败时返回 None。"""
        pass

    @abstractmethod
    def getTorrents(
        self,
        ids: Optional[Union[str, int, List[Union[str, int]]]] = None,
    ) -> List[torrent_info]:
        """获取种子列表。ids 为空时返回全部。"""
        pass

    @abstractmethod
    def getTorrentFiles(self, torrent_id: Union[int, str]) -> List[str]:
        """种子内的文件列表，路径相对于下载目录。获取失败时抛出异常。"""
        pass

    @abstractmethod
    def deleteTorrent(self, torrent_id: Union[int, str], delete: bool = False) -> None:
        """移除种子。delete 为 True 时同时删除数据。"""
        pass

    def map_path(self, path: str, inverse: bool = False) -> str:
        """在下载器路径与本机路径之间转换。"""
        if not self.source_path or not self.dest_path or not path:
            return path
        if inverse:
            return path.replace(self.source_path, self.dest_path)
        return path.replace(self.dest_path, self.source_path)

    def local_content_path(self, torrent: torrent_info) -> str:
        """种子内容（单文件或顶层文件夹）在本机的完整路径。信息不全时返回空串。"""
        if not torrent.downloadDir or not torrent.name:
            return ""
        content_path = os.path.join(torrent.downloadDir, torrent.name)
        return os.path.normpath(self.map_path(content_path, inverse=True))

    def searchByPath(
        self,
        path: str,
        cached_torrents: Optional[List[torrent_info]] = None,
    ) -> List[torrent_info]:
        """查找内容包含该本机路径的种子。

        种子内容就是这个文件，或是它的某一级上层文件夹时才算匹配。
        只比较完整路径，不比较名称：同名的文件夹种子和单文件种子可能是两份下载。
        """
        if not path:
            return []
        path = os.path.normpath(path)
        torrents = cached_torrents if cached_torrents is not None else self.getTorrents()
        matched = []
        for torrent in torrents:
            content_path = self.local_content_path(torrent)
            if content_path and is_same_or_inside(path, content_path):
                matched.append(torrent)
        return matched

    def contains_file(self, torrent: torrent_info, path: str) -> bool:
        """向下载器核对种子的文件列表里确实有这个本机文件。"""
        path = os.path.normpath(path)
        for name in self.getTorrentFiles(torrent.id):
            file_path = self.map_path(os.path.join(torrent.downloadDir, name), inverse=True)
            if os.path.normpath(file_path) == path:
                return True
        return False
