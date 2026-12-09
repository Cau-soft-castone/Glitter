"""OpenCV PP-HumanSeg와 모델 캐시를 UI 초기화 단계에서 준비한다."""
from __future__ import annotations

import hashlib
import os
import tempfile
import urllib.request
from pathlib import Path
from typing import Callable, Mapping, Sequence

import cv2
import numpy as np


MODEL_FILENAME = 'human_segmentation_pphumanseg_2023mar.onnx'
MODEL_URL = (
    'https://media.githubusercontent.com/media/opencv/opencv_zoo/main/models/'
    'human_segmentation_pphumanseg/human_segmentation_pphumanseg_2023mar.onnx'
)
MODEL_SHA256 = '552d8a984054e59b5d773d24b9b12022b22046ceb2bbc4c9aaeaceb36a9ddf24'


def sha256_file(path: Path, chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(chunk_size), b''):
            digest.update(chunk)
    return digest.hexdigest()


def _download_to_temp(
    destination: Path,
    url: str,
    expected_sha256: str,
    *,
    opener: Callable[..., object] | None = None,
    timeout: float = 60.0,
) -> Path:
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode='wb', prefix=f'.{destination.name}.', suffix='.part',
            dir=destination.parent, delete=False,
        ) as stream:
            temporary = Path(stream.name)
            response = (opener or urllib.request.urlopen)(url, timeout=timeout)
            try:
                read = getattr(response, 'read')
                while True:
                    chunk = read(1024 * 1024)
                    if not chunk:
                        break
                    stream.write(chunk)
            finally:
                close = getattr(response, 'close', None)
                if close:
                    close()
        with temporary.open('rb') as downloaded:
            prefix = downloaded.read(64)
        if prefix.startswith(b'version https://git-lfs.github.com/spec/v1'):
            raise ValueError('인물 분할 모델 URL이 Git LFS 포인터를 반환했습니다. 원본 모델 URL을 확인하세요.')
        actual = sha256_file(temporary)
        if actual.lower() != expected_sha256.lower():
            raise ValueError(
                f'인물 분할 모델 해시가 다릅니다: expected={expected_sha256} actual={actual}'
            )
        os.replace(temporary, destination)
        temporary = None
        return destination
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def ensure_model(
    cache_dir: Path | str,
    *,
    url: str = MODEL_URL,
    expected_sha256: str = MODEL_SHA256,
    opener: Callable[..., object] | None = None,
    timeout: float = 60.0,
) -> Path:
    """검증된 PP-HumanSeg 모델을 캐시하고 경로를 반환한다.

    유효한 파일은 재사용하며, 손상된 캐시는 임시 파일 다운로드 전까지 보존한다.
    새 파일은 해시를 확인한 뒤 atomic replace로 반영한다.
    """
    cache = Path(cache_dir).expanduser()
    destination = cache / MODEL_FILENAME
    if destination.is_file():
        if sha256_file(destination).lower() == expected_sha256.lower():
            return destination
        # 손상된 기존 캐시는 새 다운로드가 성공할 때까지 보존한다.
    return _download_to_temp(destination, url, expected_sha256, opener=opener, timeout=timeout)


# 호출부와 테스트에서 의미가 드러나는 이름을 함께 제공한다.
download_model = ensure_model
ensure_model_cached = ensure_model


class ModelCache:
    """PP-HumanSeg 모델 파일의 재사용 가능한 작은 캐시 경계."""

    def __init__(
        self,
        cache_dir: Path | str,
        *,
        url: str = MODEL_URL,
        expected_sha256: str = MODEL_SHA256,
        opener: Callable[..., object] | None = None,
        timeout: float = 60.0,
    ) -> None:
        self.cache_dir = Path(cache_dir).expanduser()
        self.url = url
        self.expected_sha256 = expected_sha256
        self.opener = opener
        self.timeout = timeout

    def ensure(self) -> Path:
        return ensure_model(
            self.cache_dir, url=self.url, expected_sha256=self.expected_sha256,
            opener=self.opener, timeout=self.timeout,
        )


class PPHumanSegmenter:
    INPUT_SIZE = (192, 192)

    def __init__(self, model_path: Path | str):
        path = Path(model_path)
        if not path.is_file():
            raise FileNotFoundError(f'인물 분할 모델을 찾을 수 없습니다: {path}')
        self.model_path = path
        self._network = cv2.dnn.readNet(str(path))
        self._network.setPreferableBackend(cv2.dnn.DNN_BACKEND_OPENCV)
        self._network.setPreferableTarget(cv2.dnn.DNN_TARGET_CPU)

    def segment(self, frame: np.ndarray) -> np.ndarray:
        """프레임에서 사람인 픽셀만 255인 마스크를 반환한다."""
        if frame.ndim != 3 or frame.shape[2] != 3:
            raise ValueError('BGR 3채널 프레임이 필요합니다.')
        height, width = frame.shape[:2]
        resized = cv2.resize(frame, self.INPUT_SIZE, interpolation=cv2.INTER_LINEAR)
        rgb = cv2.cvtColor(resized, cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0
        rgb = (rgb - 0.5) / 0.5
        blob = cv2.dnn.blobFromImage(rgb)
        self._network.setInput(blob)
        output = self._network.forward()
        if output.ndim != 4 or output.shape[1] < 2:
            raise RuntimeError(f'예상하지 못한 분할 모델 출력: {output.shape}')

        background = cv2.resize(output[0, 0], (width, height), interpolation=cv2.INTER_LINEAR)
        person = cv2.resize(output[0, 1], (width, height), interpolation=cv2.INTER_LINEAR)
        mask = np.where(person > background, 255, 0).astype(np.uint8)
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
        return cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)


def _component_near_face(mask: np.ndarray, bbox: Sequence[float]) -> np.ndarray:
    """좌석 영역 안에서 얼굴과 닿는 사람 성분만 남긴다."""
    count, labels, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    if count <= 1:
        return mask
    x, y, width, height = (int(round(value)) for value in bbox)
    frame_height, frame_width = mask.shape
    left, top = max(0, x), max(0, y)
    right, bottom = min(frame_width, x + width), min(frame_height, y + height)
    candidates = labels[top:bottom, left:right]
    candidates = candidates[candidates > 0]
    if candidates.size:
        values, counts = np.unique(candidates, return_counts=True)
        selected = int(values[np.argmax(counts)])
    else:
        selected = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
    return np.where(labels == selected, 255, 0).astype(np.uint8)


def split_people_by_faces(
    person_mask: np.ndarray,
    faces: Sequence[Mapping[str, object]],
) -> list[np.ndarray]:
    """사람 마스크를 얼굴 사이에서 나누고 높이 차이가 큰 이웃의 경계를 보정한다."""
    if person_mask.ndim != 2:
        raise ValueError('단일 채널 사람 마스크가 필요합니다.')
    if not faces:
        return []
    indexed = []
    for original_index, face in enumerate(faces):
        bbox = face.get('bbox')
        if not isinstance(bbox, (tuple, list)) or len(bbox) != 4:
            continue
        try:
            x, _, width, _ = (float(value) for value in bbox)
        except (TypeError, ValueError):
            continue
        indexed.append((x + width / 2, original_index, bbox))
    indexed.sort(key=lambda value: value[0])
    if not indexed:
        return [np.zeros_like(person_mask) for _ in faces]

    frame_width = person_mask.shape[1]
    boundaries = [0]
    for left_face, right_face in zip(indexed, indexed[1:]):
        left_center, right_center = left_face[0], right_face[0]
        boundary = (left_center + right_center) / 2
        left_x, left_y, left_width, left_height = (float(value) for value in left_face[2])
        right_x, right_y, right_width, right_height = (float(value) for value in right_face[2])
        # 높이가 다른 착석자의 어깨가 인접 좌석에 걸치면, 얼굴 중심의
        # 단순 중간선이 위쪽 사람의 어깨를 아래쪽 화자에게 배정할 수 있다.
        if right_y + right_height < left_y:
            boundary = min(boundary, max(left_x + left_width, right_x - right_width * 0.85))
        elif left_y + left_height < right_y:
            boundary = max(boundary, min(right_x, left_x + left_width * 1.85))
        # 경계가 어느 한쪽 얼굴 중심을 넘어서 인물 영역을 비우지 않게 한다.
        boundary = max(left_center, min(right_center, boundary))
        boundaries.append(int(round(boundary)))
    boundaries.append(frame_width)
    results = [np.zeros_like(person_mask) for _ in faces]
    for seat_index, (_, original_index, bbox) in enumerate(indexed):
        left = max(0, boundaries[seat_index])
        right = min(frame_width, boundaries[seat_index + 1])
        seat_mask = np.zeros_like(person_mask)
        seat_mask[:, left:right] = person_mask[:, left:right]
        results[original_index] = _component_near_face(seat_mask, bbox)
    return results
