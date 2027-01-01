"""Run after installing requirements, without connecting to a camera."""
import numpy as np
from app import body_model, detect, load, data
from reid import Encoder


def main():
    load()
    detector = body_model()
    blank = np.zeros((480, 640, 3), dtype=np.uint8)
    assert not detect(blank)
    assert not detector.update(blank)
    encoder = Encoder(data)
    vector = encoder.encode(np.random.default_rng(42).integers(0,256,(256,128,3),dtype=np.uint8))
    assert vector and np.isclose(np.linalg.norm(np.frombuffer(vector,dtype=np.float32)),1)
    detector.reset()
    ids = []
    for x in range(10, 15):
        detections = detector.sv.Detections(
            xyxy=np.array([[x, 20, x+80, 250]], dtype=np.float32),
            confidence=np.array([.95], dtype=np.float32),
            class_id=np.array([0], dtype=int))
        tracks = detector.tracker.update_with_detections(detections)
        ids.append(int(tracks.tracker_id[0]))
    assert len(set(ids)) == 1
    print('OSNet 特征提取、空画面推理和 ByteTrack 连续追踪自检通过')


if __name__ == '__main__':
    main()
