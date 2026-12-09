#!/usr/bin/env python3
"""평가·백업용 녹화: 미리보기 창에 경과 시간과 안내 문구를 띄우고, 영상(cv2)+오디오(PyAudio, 장치 이름 선택)를 받아 ffmpeg 로 합친다.

  python scripts/eval/record_clip.py data/eval/20261027_3p_t1.mp4 --duration 185 --microphone MacBook

ffmpeg 단독 녹화는 창이 없어 시작 여부를 알 수 없고 장치 번호가 바뀌면 아이폰 마이크가 잡히는 문제가 있어(10/24) 따로 둔다.
안내 문구는 docs/recording_scripts.md 대본 A 의 구간을 따른다 (준비 3초 → 박수 → 대본 진행). 종료 Esc.
"""
import argparse, subprocess, threading, time, wave
import cv2, pyaudio

CUES = [(0, '준비...'), (3, '박수!'), (4.5, '0:10 순차 발언 (A→B→C)'), (34.5, '침묵 10초'), (44.5, '빠른 교대'),
        (74.5, '맞장구·웃음'), (89.5, '동시 발화 1'), (109.5, '옆모습'), (129.5, '끼어들기'), (149.5, '긴 발언'), (164.5, '마무리')]


def pick_mic(pa, name):
    for i in range(pa.get_device_count()):
        d = pa.get_device_info_by_index(i)
        if d['maxInputChannels'] > 0 and name.casefold() in d['name'].casefold():
            return i, d['name']
    names = [pa.get_device_info_by_index(i)['name'] for i in range(pa.get_device_count()) if pa.get_device_info_by_index(i)['maxInputChannels'] > 0]
    raise SystemExit(f'마이크를 찾을 수 없습니다: {name!r}. 사용 가능: {names}')


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('out'); ap.add_argument('--duration', type=float, default=185)
    ap.add_argument('--microphone', default='MacBook'); ap.add_argument('--camera', type=int, default=0)
    ap.add_argument('--width', type=int, default=1280); ap.add_argument('--height', type=int, default=720)
    ap.add_argument('--no-cues', action='store_true', help='대본 안내 문구 없이 시간만 표시')
    a = ap.parse_args()
    pa = pyaudio.PyAudio(); dev, dev_name = pick_mic(pa, a.microphone); print('[마이크]', dev_name, flush=True)
    cap = cv2.VideoCapture(a.camera); cap.set(cv2.CAP_PROP_FRAME_WIDTH, a.width); cap.set(cv2.CAP_PROP_FRAME_HEIGHT, a.height)
    ok, f = cap.read()
    if not ok: raise SystemExit('카메라를 열 수 없습니다.')
    h, w = f.shape[:2]
    vw = cv2.VideoWriter(a.out + '.video.mp4', cv2.VideoWriter_fourcc(*'mp4v'), 30, (w, h))
    wf = wave.open(a.out + '.audio.wav', 'wb'); wf.setnchannels(1); wf.setsampwidth(2); wf.setframerate(16000)
    stream = pa.open(format=pyaudio.paInt16, channels=1, rate=16000, input=True, frames_per_buffer=480, input_device_index=dev, start=False)
    stop = threading.Event()

    def rec_audio():
        while not stop.is_set():
            wf.writeframes(stream.read(480, exception_on_overflow=False))

    stream.start_stream(); stream.read(480, exception_on_overflow=False)     # 장치 기동 지연은 녹화에 포함하지 않는다
    t0 = time.perf_counter(); threading.Thread(target=rec_audio, daemon=True).start()
    n = 0
    while True:
        ok, f = cap.read(); t = time.perf_counter() - t0
        if not ok or t >= a.duration: break
        vw.write(f); n += 1
        cue = '' if a.no_cues else next((c for s, c in reversed(CUES) if t >= s), '')
        disp = f.copy()
        cv2.putText(disp, f'REC {t:5.1f}s / {a.duration:.0f}s', (20, 40), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (0, 0, 255), 3)
        if cue: cv2.putText(disp, cue, (20, 100), cv2.FONT_HERSHEY_SIMPLEX, 1.4, (0, 255, 255), 4)
        cv2.imshow('REC (Esc 종료)', disp)
        if cv2.waitKey(1) & 0xFF == 27: break
    stop.set(); time.sleep(0.1); stream.stop_stream(); stream.close(); pa.terminate(); wf.close(); vw.release(); cap.release(); cv2.destroyAllWindows()
    fps = n / max(t, 1e-6); print(f'[녹화] {n}프레임 {t:.1f}s → {fps:.2f}fps', flush=True)
    subprocess.run(['ffmpeg', '-y', '-v', 'error', '-r', f'{fps:.3f}', '-i', a.out + '.video.mp4', '-i', a.out + '.audio.wav',
                    '-c:v', 'libx264', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-shortest', a.out], check=True)
    import os; os.remove(a.out + '.video.mp4'); os.remove(a.out + '.audio.wav')
    print('[저장]', a.out, flush=True)


if __name__ == '__main__':
    main()
