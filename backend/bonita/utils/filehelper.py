# -*- coding: utf-8 -*-
import os
import pathlib
import re
import errno
import shutil
import stat
import logging
from enum import Enum as PyEnum

video_type = set(['.mp4', '.avi', '.rmvb', '.wmv', '.strm',
                  '.mov', '.mkv', '.flv', '.ts', '.m2ts', '.webm', '.iso'])
subext_type = set(['.ass', '.srt', '.sub', '.ssa', '.smi', '.idx', '.sup',
                   '.psb', '.usf', '.xss', '.ssf', '.rt', '.lrc', '.sbv', '.vtt', '.ttml'])

video_filter = set(['*.mp4', '*.avi', '*.rmvb', '*.wmv', '*.strm',
                    '*.mov', '*.mkv', '*.flv', '*.ts', '*.m2ts', '*.webm', '*.iso'])
ext_filter = set(['*.ass', '*.srt', '*.sub', '*.ssa', '*.smi', '*.idx', '*.sup',
                  '*.psb', '*.usf', '*.xss', '*.ssf', '*.rt', '*.lrc', '*.sbv', '*.vtt', '*.ttml'])

# 分集标识，如 -EP01，编号固定补零到两位
RE_PART_MARKER = re.compile(r"[-_]ep\d{2,}(?![a-z0-9])", re.IGNORECASE)

logger = logging.getLogger(__name__)


class OperationMethod(PyEnum):
    """ 操作类型: 1. 硬链接 2. 软链接 3. 移动 4. 复制
    """
    HARD_LINK = 1
    SYMLINK = 2
    MOVE = 3
    COPY = 4


def findAllFilesWithSuffix(root, suffix, escape_folder: list[str] = [], escape_file: list[str] = []):
    """ 查找root目录下的所有文件
    :param root: 根目录
    :param suffix: 后缀列表
    :param escape_folder: 跳过目录列表
    :param escape_file: 跳过文件列表
    """
    default_exclude_folder = ['@eaDir']
    default_exclude_file = ['.DS_Store', '.drive_sync']
    escape_folder.extend(default_exclude_folder)
    escape_file.extend(default_exclude_file)
    escape_folder = set(escape_folder)
    escape_file = set(escape_file)

    suffix = set(s.lower() for s in suffix)
    result = []
    try:
        for path, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if d not in escape_folder]
            for file in files:
                if file in escape_file:
                    continue
                file_suffix = os.path.splitext(file)[1].lower()
                if file_suffix in suffix:
                    result.append(os.path.join(path, file))
    except Exception as e:
        logger.error(f"[!] findAllFilesWithSuffix failed {root}")
        logger.error(e)
    return result


def has_video_files(directory_path: str, ignore_paths=()) -> bool:
    """目录中（含子目录）是否还有视频，或尚未下载完成的文件

    用于决定能否删除整个目录，所以读取失败时返回 True，宁可不删。

    Args:
        directory_path: 要检查的目录路径
        ignore_paths: 不计入的文件完整路径
    """
    if not os.path.isdir(directory_path):
        return False
    ignored = {os.path.normpath(p) for p in ignore_paths}

    def _raise(error):
        raise error

    try:
        for path, dirs, files in os.walk(directory_path, onerror=_raise):
            dirs[:] = [d for d in dirs if d != '@eaDir']
            for name in files:
                if not is_video_file(name) and not is_incomplete_download(name):
                    continue
                if os.path.normpath(os.path.join(path, name)) not in ignored:
                    return True
        return False
    except OSError as e:
        logger.error(f"检查目录失败，按仍有视频处理: {directory_path}: {e}")
        return True


def cleanFilebyNameSuffix(root, basename, suffixes):
    """ 删除指定目录下文件名以basename开头且后缀匹配的文件
    :param root: 根目录路径
    :param basename: 文件名前缀
    :param suffixes: 文件后缀，可以是单一字符串或字符串集合
    """
    try:
        for file in os.scandir(root):
            path = file.path
            if file.is_dir():
                cleanFilebyNameSuffix(path, basename, suffixes)
            elif file.is_file():
                fname, ext = os.path.splitext(file.name)
                if ext.lower() in suffixes and fname.startswith(basename):
                    logger.debug(f"Removing file: {path}")
                    os.remove(path)
    except PermissionError as e:
        logger.warning(f"Permission denied: {e}")
    except OSError as e:
        logger.error(f"OS error occurred: {e}")


def cleanFolderWithoutSuffix(root, suffixes):
    """ 删除指定目录下不包含指定后缀文件的目录及其子目录
    :param root: 根目录路径
    :param suffixes: 文件后缀集合
    """
    has_suffix = False
    try:
        for entry in os.scandir(root):
            path = entry.path
            if entry.is_dir():
                if cleanFolderWithoutSuffix(path, suffixes):
                    has_suffix = True
            elif entry.is_file():
                _, ext = os.path.splitext(entry.name)
                if ext.lower() in suffixes:
                    has_suffix = True
                    break
        if not has_suffix:
            logger.info(f"Removing folder without target suffixes: {root}")
            shutil.rmtree(root, ignore_errors=True)
    except PermissionError as e:
        logger.warning(f"Permission denied: {e}")
        return True
    except OSError as e:
        logger.error(f"OS error occurred: {e}")
        return True
    return has_suffix


_IMAGE_SIDECAR_MARKS = ("-fanart", "-poster", "-thumb")
_IMAGE_SIDECAR_EXTS = {".jpg", ".jpeg", ".png"}


def attached_to_stem(name: str, stem: str) -> bool:
    """文件是否是这个主文件名的视频或旁边文件。"""
    if not stem or not name.startswith(stem):
        return False
    rest = name[len(stem):]
    ext = os.path.splitext(name)[1].lower()
    if ext in video_type and rest.lower() == ext:
        return True
    if rest.lower() == ".nfo":
        return True
    if ext in _IMAGE_SIDECAR_EXTS and rest[: -len(ext)].lower() in _IMAGE_SIDECAR_MARKS:
        return True
    if ext in subext_type and rest.startswith((".", "-")):
        return True
    return False


def remove_previous_output(old_path: str, new_path: str = ""):
    """目标路径变化后：按完整路径删除旧视频，再按旧文件名清理同目录 NFO、海报、字幕。

    视频用整路径移除（与原先逻辑一致）。旁边文件命名有规律（同名 .nfo /
    -poster/-thumb/-fanart、同名字幕），按旧文件名匹配即可；新旧名字不同就不会误伤。
    """
    if not old_path:
        return
    old_path = os.path.abspath(old_path)
    new_path = os.path.abspath(new_path) if new_path else ""
    if new_path and os.path.normpath(old_path) == os.path.normpath(new_path):
        return

    if os.path.lexists(old_path):
        try:
            logger.info(f"清理旧文件: {os.path.basename(old_path)}")
            os.remove(old_path)
        except OSError as e:
            logger.warning(f"清理旧文件失败 {os.path.basename(old_path)}: {e}")

    folder = os.path.dirname(old_path)
    old_stem = os.path.splitext(os.path.basename(old_path))[0]
    if not old_stem or not os.path.isdir(folder):
        return
    try:
        entries = list(os.scandir(folder))
    except OSError as e:
        logger.warning(f"无法读取旧文件目录: {e}")
        return
    for entry in entries:
        if not entry.is_file():
            continue
        path = os.path.abspath(entry.path)
        if os.path.normpath(path) == os.path.normpath(old_path):
            continue
        name = entry.name
        if not attached_to_stem(name, old_stem):
            continue
        if RE_PART_MARKER.search(name) and not RE_PART_MARKER.search(old_stem):
            continue
        try:
            logger.info(f"清理旧文件: {name}")
            os.remove(path)
        except OSError as e:
            logger.warning(f"清理旧文件失败 {name}: {e}")
    try:
        if os.path.isdir(folder) and not any(os.scandir(folder)):
            os.rmdir(folder)
            logger.info(f"清理空目录: {folder}")
    except OSError as e:
        logger.warning(f"清理空目录失败 {folder}: {e}")


def remove_media_file(file_path: str, protected_folders=()):
    """删除一个视频文件和只属于它的旁边文件，再清理不再有视频的所在目录。

    视频只按完整路径删除，同目录的其他视频一律不动。
    旁边文件（NFO、海报、字幕）如果也属于同目录的另一个视频，则保留。

    Args:
        file_path: 视频文件完整路径
        protected_folders: 任务根目录。这些目录及其上级目录不会被删除
    """
    if not file_path:
        return
    file_path = os.path.abspath(file_path)
    folder, filename = os.path.split(file_path)
    stem = os.path.splitext(filename)[0]
    if not stem or not os.path.isdir(folder):
        return
    if os.path.isdir(file_path) and not os.path.islink(file_path):
        logger.warning(f"路径是目录，不删除: {file_path}")
        return

    try:
        if os.path.lexists(file_path):
            os.remove(file_path)
            logger.info(f"clean file [{file_path}]")
        names = [entry.name for entry in os.scandir(folder) if entry.is_file()]
    except OSError as e:
        logger.error(f"删除文件失败，保留旁边文件和目录 {file_path}: {e}")
        return

    other_stems = []
    for name in names:
        # 未完成的文件形如 xxx.mp4.!qB，先去掉临时后缀
        video_name = os.path.splitext(name)[0] if is_incomplete_download(name) else name
        if is_video_file(video_name):
            other_stems.append(os.path.splitext(video_name)[0])
    for name in names:
        if is_video_file(name) or not attached_to_stem(name, stem):
            continue
        if RE_PART_MARKER.search(name) and not RE_PART_MARKER.search(stem):
            continue
        if any(len(other) >= len(stem) and attached_to_stem(name, other) for other in other_stems):
            continue
        path = os.path.join(folder, name)
        try:
            os.remove(path)
            logger.info(f"clean file [{path}]")
        except OSError as e:
            logger.warning(f"删除旁边文件失败 {path}: {e}")

    if any(is_same_or_inside(protected, folder) for protected in protected_folders):
        return
    if not has_video_files(folder):
        logger.info(f"Removing folder without videos: {folder}")
        shutil.rmtree(folder, ignore_errors=True)


def is_same_or_inside(path: str, folder: str) -> bool:
    """path 是否就是 folder，或位于 folder 之内。按目录层级比较，不做名称前缀匹配。"""
    path = os.path.normpath(path)
    folder = os.path.normpath(folder)
    return path == folder or path.startswith(folder.rstrip(os.sep) + os.sep)


def moveSubs(srcfolder, destfolder, basename, newname, saved=True):
    """ 移动字幕
    :param saved    True: 复制字幕  False: 移动字幕
    """
    dirs = os.scandir(srcfolder)
    for file in dirs:
        filename = file.name
        filepath = file.path
        if file.is_dir():
            continue
        (path, ext) = os.path.splitext(filename)
        if ext.lower() in subext_type and path.startswith(basename):
            newpath = path.replace(basename, newname)
            logger.debug("[-] - copy sub  " + filepath)
            newfile = os.path.join(destfolder, newpath + ext)
            if saved:
                shutil.copyfile(filepath, newfile)
            else:
                shutil.move(filepath, newfile)
            # modify permission
            os.chmod(newfile, stat.S_IRWXU | stat.S_IRGRP |
                     stat.S_IWGRP | stat.S_IROTH | stat.S_IWOTH)


def forceSymlink(srcpath, dstpath):
    """ create symlink
    https://stackoverflow.com/questions/8299386/modifying-a-symlink-in-python
    """
    try:
        os.symlink(srcpath, dstpath)
    except OSError as e:
        if e.errno == errno.EEXIST:
            os.remove(dstpath)
            os.symlink(srcpath, dstpath)
        else:
            raise e


def forceHardlink(srcpath, dstpath):
    """ create hard link
    """
    try:
        os.link(srcpath, dstpath)
    except OSError as e:
        if e.errno == errno.EEXIST:
            os.remove(dstpath)
            os.link(srcpath, dstpath)
        else:
            raise e


def linkFile(srcpath, dstpath, operation: OperationMethod):
    """ 链接文件
    params: linktype: 操作方式

    https://stackoverflow.com/questions/41941401/how-to-find-out-if-a-folder-is-a-hard-link-and-get-its-real-path
    """
    if not os.path.exists(srcpath):
        raise FileNotFoundError(f"source file not found: {srcpath}")

    same_file = False
    try:
        same_file = os.path.exists(dstpath) and os.path.samefile(srcpath, dstpath)
    except OSError:
        same_file = False

    if same_file and operation == OperationMethod.HARD_LINK:
        logger.debug("[!] same file already exists")
    elif pathlib.Path(dstpath).is_symlink() and os.readlink(dstpath) == srcpath and operation == OperationMethod.SYMLINK:
        logger.debug("[!] link file already exists")
    else:
        dstfolder = os.path.dirname(dstpath)
        if not os.path.exists(dstfolder):
            os.makedirs(dstfolder)
        logger.debug("[-] create link from [{}] to [{}]".format(srcpath, dstpath))
        if operation == OperationMethod.SYMLINK:
            forceSymlink(srcpath, dstpath)
        elif operation == OperationMethod.HARD_LINK:
            forceHardlink(srcpath, dstpath)
        elif operation == OperationMethod.MOVE:
            shutil.move(srcpath, dstpath)
        elif operation == OperationMethod.COPY:
            shutil.copyfile(srcpath, dstpath)


def replaceCJK(base: str):
    """ 尝试替换 CJK 字符
    https://stackoverflow.com/questions/1366068/whats-the-complete-range-for-chinese-characters-in-unicode

    https://www.unicode.org/charts/charindex.html

    eg: 你好  [4k修复] (实例1)
    """
    tmp = base
    for n in re.findall(r'[\(\[\（](.*?)[\)\]\）]', base):
        if re.findall(r'[\u3000-\u33FF\u4e00-\u9fff]+', n):
            try:
                # Escape special regex characters in 'n'
                escaped_n = re.escape(n)
                cop = re.compile(r"[\(\[\（]" + escaped_n + r"[\)\]\）]")
                tmp = cop.sub('', tmp)
            except Exception as e:
                print(f"replaceCJK error occurred: {e}")
                pass
    tmp = re.sub(r'[\u3000-\u33FF\u4e00-\u9fff]+', '', tmp)
    tmp = cleanParentheses(tmp)
    tmp = re.sub(r'(\W)\1+', r'\1', tmp).lstrip(' !?@#$.:：]）)').rstrip(' !?@#$.:：[(（')
    return tmp


def cleanParentheses(text: str) -> str:
    """清理多余的括号"""
    while '()' in text or '[]' in text or '（）' in text:
        text = text.replace('()', '').replace('[]', '').replace('（）', '')
    return text


def replaceRegex(base: str, regex: str):
    cop = re.compile(regex, re.IGNORECASE | re.X | re.S)
    base = cop.sub('', base)
    base = re.sub(r'(\W)\1+', r'\1', base).lstrip(' !?@#$.:：]）)').rstrip(' !?@#$.:：[(（')
    return base


def is_video_file(filepath: str) -> bool:
    """Check if the file is a video file"""
    ext = os.path.splitext(filepath)[1].lower()
    is_video = ext in video_type
    return is_video


# Transmission .part、qBittorrent .!qB、浏览器未完成下载等
_INCOMPLETE_SUFFIXES = ('.part', '.!qb', '.partial', '.crdownload', '.tmp')


def is_incomplete_download(filepath: str) -> bool:
    """下载器尚未完成的临时文件，监控时应跳过。"""
    name = os.path.basename(filepath).lower()
    return name.endswith(_INCOMPLETE_SUFFIXES)

def sanitize_path(name: str) -> str:
    """
    清理字符串，使其可以作为合法的文件名或目录名。
    将Windows和Linux/macOS上非法的字符替换为下划线。
    """
    if not name:
        return ""
    # 替换在路径中非法的字符
    return re.sub(r'[\\/:*?"<>|]', '_', name)
