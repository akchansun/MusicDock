"""整单下载：跳过曲库里已有的、队列里正在下的，以及同一次提交里的重复项。"""

from pathlib import Path

from musicdock.download import DownloadManager
from musicdock.library import Library
from musicdock.models import Track
from musicdock.search import SearchService


def _track(source_id: str) -> Track:
    return Track(source="netease", source_id=source_id, title=f"歌曲{source_id}", artists=["歌手"])


def _manager(tmp_path: Path) -> tuple[DownloadManager, Library]:
    library = Library(tmp_path / "library.db")
    manager = DownloadManager(library=library, search=SearchService(), lyrics=object())
    return manager, library


def test_enqueue_skips_duplicates_saved_files_and_active_jobs(tmp_path: Path):
    manager, library = _manager(tmp_path)
    kept = tmp_path / "kept.mp3"
    kept.write_bytes(b"ID3")
    missing = tmp_path / "missing.mp3"
    library.add(
        uid="netease:saved",
        source="netease",
        source_id="saved",
        title="已有",
        artists=["歌手"],
        album="",
        quality="320k",
        ext="mp3",
        path=kept,
        size=3,
        duration=10,
        cover_url="",
        provider="测试",
        lyrics=False,
    )
    library.add(
        uid="netease:gone",
        source="netease",
        source_id="gone",
        title="文件已删",
        artists=["歌手"],
        album="",
        quality="320k",
        ext="mp3",
        path=missing,
        size=3,
        duration=10,
        cover_url="",
        provider="测试",
        lyrics=False,
    )

    first = manager.enqueue(
        [_track("saved"), _track("saved"), _track("new"), _track("gone"), _track("new")],
        "320k",
    )
    assert first["count"] == 2
    assert {job["track"]["source_id"] for job in first["jobs"]} == {"new", "gone"}
    assert first["skipped_saved"] == 1
    assert first["skipped_duplicate"] == 2
    assert first["skipped_queued"] == 0

    second = manager.enqueue([_track("new"), _track("another")], "320k")
    assert second["count"] == 1
    assert second["jobs"][0]["track"]["source_id"] == "another"
    assert second["skipped_queued"] == 1


def test_failed_download_can_be_retried(tmp_path: Path):
    manager, _library = _manager(tmp_path)
    report = manager.enqueue([_track("retry-me")], "320k")
    job_id = report["jobs"][0]["id"]
    manager.jobs[job_id].status = "failed"
    manager.jobs[job_id].error = "需要会员或该曲目未开放公开播放"

    retried = manager.retry(job_id)
    assert retried is not None
    assert retried["count"] == 1
    assert retried["jobs"][0]["track"]["source_id"] == "retry-me"
    assert retried["jobs"][0]["id"] != job_id
    assert job_id not in manager.jobs
    assert manager.retry(retried["jobs"][0]["id"]) is None

    failed_id = retried["jobs"][0]["id"]
    manager.jobs[failed_id].status = "failed"
    manager.jobs[failed_id].error = "存在同名文件，跳过下载"
    bulk = manager.retry_failed()
    assert bulk["count"] == 0
    assert manager.dismiss(failed_id) is True
    assert failed_id not in manager.jobs
    assert manager.clear_failed()["count"] == 0


def test_same_name_file_matches_lx_rule(tmp_path: Path):
    from musicdock.download import SAME_NAME_MESSAGE, same_name_file

    kept = tmp_path / "歌手 - 歌名.mp3"
    kept.write_bytes(b"x" * 200)
    tiny = tmp_path / "歌手 - 空壳.mp3"
    tiny.write_bytes(b"x" * 20)
    assert same_name_file(kept)
    assert not same_name_file(tiny)
    assert not same_name_file(tmp_path / "没有.mp3")
    assert SAME_NAME_MESSAGE == "存在同名文件，跳过下载"


def test_failed_queue_records_can_be_cleared_and_stay_gone(tmp_path: Path):
    manager, library = _manager(tmp_path)
    report = manager.enqueue([_track("gone"), _track("keep-done")], "320k")
    failed_id = next(job["id"] for job in report["jobs"] if job["track"]["source_id"] == "gone")
    done_id = next(job["id"] for job in report["jobs"] if job["track"]["source_id"] == "keep-done")
    manager.jobs[failed_id].status = "failed"
    manager.jobs[failed_id].error = "需要会员或该曲目未开放公开播放"
    manager.jobs[done_id].status = "done"
    manager._persist()

    cleared = manager.clear_failed()
    assert cleared["count"] == 1
    assert failed_id not in manager.jobs
    assert done_id in manager.jobs

    revived, _ = _manager(tmp_path)
    revived._restore()
    assert failed_id not in revived.jobs
    assert revived.jobs[done_id].status == "done"
    assert library.path == manager.library.path


def test_unfinished_downloads_resume_after_restart(tmp_path: Path):
    manager, library = _manager(tmp_path)
    report = manager.enqueue([_track("keep"), _track("done")], "lossless")
    done_id = next(job["id"] for job in report["jobs"] if job["track"]["source_id"] == "done")
    manager.jobs[done_id].status = "downloading"
    saved = tmp_path / "saved.mp3"
    saved.write_bytes(b"audio")
    library.add(
        uid="netease:saved",
        source="netease",
        source_id="saved",
        title="已有",
        artists=["歌手"],
        album="",
        quality="320k",
        ext="mp3",
        path=saved,
        size=5,
        duration=20,
        cover_url="",
        provider="测试",
        lyrics=False,
    )
    manager.enqueue([_track("saved")], "lossless")
    manager.jobs[done_id].status = "downloading"
    manager._persist()

    revived, _ = _manager(tmp_path)
    revived._restore()
    resumed = [job for job in revived.jobs.values() if job.status == "queued"]
    assert {job.track.source_id for job in resumed} == {"keep", "done"}
    assert revived.queue.qsize() == 2
    assert revived.resumed == 2
    assert all(job.note == "继续上次未完成的下载" for job in resumed)
