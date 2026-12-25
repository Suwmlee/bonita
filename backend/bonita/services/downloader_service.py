import logging
import os
from typing import Dict, Iterable, List, Tuple

from sqlalchemy.orm import Session

from bonita.db.models.record import TransRecords
from bonita.modules.downloader.base_client import BaseDownloadClient, torrent_info
from bonita.modules.downloader.qbittorrent import QBittorrentClient
from bonita.modules.downloader.transmission import TransmissionClient
from bonita.services.setting_service import SettingService
from bonita.utils.filehelper import has_video_files

logger = logging.getLogger(__name__)


class DownloaderService:
    """下载器服务。已启用的客户端都会参与查种和删种。"""

    def __init__(self, session: Session):
        self.session = session
        self.setting_service = SettingService(session)
        self._clients: List[BaseDownloadClient] = []
        self._cached_torrents: Dict[BaseDownloadClient, List[torrent_info]] = {}

    def initialize(self) -> bool:
        """初始化所有已启用的下载客户端。任一连接成功即视为可用。"""
        self._clients = []
        self._cached_torrents = {}
        self._connect_transmission()
        self._connect_qbittorrent()
        return self.is_enabled()

    def _connect_transmission(self) -> None:
        settings = self.setting_service.get_transmission_settings()
        if not settings.get("enabled"):
            return
        client = TransmissionClient()
        if client.initialize(
            url=settings.get("transmission_host", ""),
            username=settings.get("transmission_username", ""),
            password=settings.get("transmission_password", ""),
            source_path=settings.get("transmission_source_path", ""),
            dest_path=settings.get("transmission_dest_path", ""),
        ):
            self._clients.append(client)

    def _connect_qbittorrent(self) -> None:
        settings = self.setting_service.get_qbittorrent_settings()
        if not settings.get("enabled"):
            return
        client = QBittorrentClient()
        if client.initialize(
            url=settings.get("qbittorrent_host", ""),
            username=settings.get("qbittorrent_username", ""),
            password=settings.get("qbittorrent_password", ""),
            source_path=settings.get("qbittorrent_source_path", ""),
            dest_path=settings.get("qbittorrent_dest_path", ""),
        ):
            self._clients.append(client)

    def is_enabled(self) -> bool:
        return bool(self._clients)

    def load_all_torrents(self) -> List[torrent_info]:
        if not self.is_enabled():
            return []

        loaded: List[torrent_info] = []
        for client in self._clients:
            if client not in self._cached_torrents:
                self._cached_torrents[client] = client.getTorrents()
                logger.info(
                    "Fetched %s torrents from %s",
                    len(self._cached_torrents[client]),
                    client.__class__.__name__,
                )
            loaded.extend(self._cached_torrents[client])
        return loaded

    def _has_records_inside(self, folder: str) -> bool:
        """目录内是否有现存记录的源文件。只查数据库，挂载掉线读不到文件时仍然有效。"""
        return self.session.query(TransRecords.id).filter(
            TransRecords.srcpath.startswith(folder + os.sep, autoescape=True)
        ).first() is not None

    def delete_torrent_by_record(
        self,
        record: TransRecords,
        check_video_files: bool = True,
        deleting_paths: Iterable[str] = (),
    ) -> Tuple[int, int]:
        """删除记录源文件对应的种子。记录本身须已从数据库删除。

        种子必须包含这个源文件，且不包含其他记录的源文件；无法核对时跳过。

        Args:
            record: 转移记录
            check_video_files: 种子目录里还有其他视频时跳过
            deleting_paths: 同一批正在删除的源文件，不算作其他视频
        """
        if not self.is_enabled() or not record.srcpath:
            return 0, 0

        deleted_count = 0
        skipped_count = 0
        ignore_paths = {record.srcpath, *deleting_paths}
        for client in self._clients:
            torrents = client.searchByPath(
                record.srcpath,
                cached_torrents=self._cached_torrents.get(client),
            )
            for torrent in torrents:
                content_path = client.local_content_path(torrent)
                try:
                    if not client.contains_file(torrent, record.srcpath):
                        reason = "种子不包含该源文件"
                    elif self._has_records_inside(content_path):
                        reason = "种子包含其他记录的源文件"
                    elif check_video_files and has_video_files(content_path, ignore_paths):
                        reason = "种子目录还有其他视频"
                    else:
                        reason = ""
                except Exception as e:
                    reason = f"无法核对种子文件: {e}"
                if reason:
                    logger.warning("跳过删除种子 %s (%s): %s", torrent.name, content_path, reason)
                    skipped_count += 1
                    continue

                logger.info("Deleting torrent: %s at %s", torrent.name, content_path)
                client.deleteTorrent(torrent.id, delete=True)
                deleted_count += 1
                # 同一批的其他记录可能属于同一个种子，避免重复删除
                cached = self._cached_torrents.get(client, [])
                if torrent in cached:
                    cached.remove(torrent)

        return deleted_count, skipped_count

    def delete_torrents_by_records(
        self,
        records: List[TransRecords],
        check_video_files: bool = True,
    ) -> Tuple[int, int]:
        if not self.is_enabled():
            logger.warning("No download client is initialized")
            return 0, 0

        self.load_all_torrents()

        total_deleted = 0
        total_skipped = 0
        deleting_paths = [record.srcpath for record in records if record.srcpath]
        for record in records:
            deleted, skipped = self.delete_torrent_by_record(record, check_video_files, deleting_paths)
            total_deleted += deleted
            total_skipped += skipped
        return total_deleted, total_skipped
