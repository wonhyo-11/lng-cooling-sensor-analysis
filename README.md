# LNG 냉각 실험 · 원본 평균 온도는 왜 4.8°C나 낮게 나왔을까?

**2026 엔지니어링 공모전** · 시계열 센서 데이터 정제 / 이상치 분석 / Python · Pandas · Matplotlib

LNG 냉열 기반 데이터센터 하이브리드 냉각 시스템의 축소 모형 실험에서 CPU 풀로드 센서 로그 9개(10~30분)를 수집했다. 그런데 밀폐·무냉각(`Closed / No Ice`) 30분 실험의 단순 평균 온도는 **69.74°C**였다. 코어 클럭이 3,000 MHz 아래로 떨어진 구간을 제거하고 다시 계산하자 평균은 **74.56°C로 4.82°C 올라갔다.**

과열될수록 클럭 쓰로틀링이 자주 걸려 온도가 순간적으로 20°C 가까이 꺾였고, 이 구간이 그대로 섞이면서 **가장 뜨거운 조건일수록 단순 평균이 오히려 낮게 과소추정**되는 왜곡이 생겼다.

![Exp 3 Closed/No Ice 30분 원본 온도·정제 온도·코어 클럭 진단 그래프](outputs/figures/exp3_closed_no_ice_cleaning_diagnostic.png)

*Exp 3(`Closed / No Ice`, 30분) 진단 결과. 3.5분 이후 코어 클럭이 3,000 MHz 아래로 반복 하락하면서 원본 온도(회색)가 급락하지만, 정상 클럭 구간만 남긴 정제 곡선(빨강)은 60°C에서 87°C까지 꾸준히 상승한다.*

[분석 파이프라인](scripts/analyze_cooling.py) · [요약 지표 CSV](outputs/summary_metrics.csv) · [단위 테스트](tests/test_cleaning.py) · [다른 프로젝트](https://github.com/wonhyo-11)

---

## 세 회차 · 9개 실측 로그 비교

실제 HWiNFO Windows CSV에는 UTF-8 헤더와 CP949 바이트 혼재, `MM:SS.s`와 `HH:MM:SS.fff` 시간 포맷 혼재가 있었다. 이를 통일 파싱한 뒤 CPU 사용률 ≥ 95% 연속 3샘플을 풀로드 시작점으로 잡고, **결측값 · CPU < 95% · 코어 클럭 < 3,000 MHz · 롤링 중앙값(11샘플) ±3°C 이탈** 구간을 제거했다.

![실험 회차별 정제 평균 온도 및 이상치 제거율 비교](outputs/figures/cooling_summary_comparison.png)

| 회차 | 냉각 조건 | 풀로드 행 | 유효 행 | 제거율 | 원본 평균 | **정제 평균** | 정제 최대 | 정제 평균 클럭 |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| Exp 1 (10m) | Open / No Ice | 299 | 221 | 26.1% | 58.34°C | **62.99°C** | 66.0°C | 3591.7 MHz |
| Exp 1 (15m) | Closed / No Ice | 448 | 265 | 40.8% | 65.56°C | **71.75°C** | 81.0°C | 3588.6 MHz |
| Exp 1 (15m) | Closed / With Ice | 448 | 362 | 19.2% | 56.76°C | **60.13°C** | 62.0°C | 3591.5 MHz |
| Exp 2 (20m) | Open / No Ice | 598 | 409 | 31.6% | 57.62°C | **63.61°C** | 76.0°C | 3591.2 MHz |
| Exp 2 (20m) | Closed / No Ice | 598 | 353 | 41.0% | 66.92°C | **72.80°C** | 83.0°C | 3588.8 MHz |
| Exp 2 (20m) | Closed / With Ice | 598 | 429 | 28.3% | 54.66°C | **59.41°C** | 62.0°C | 3591.3 MHz |
| Exp 3 (30m) | Open / No Ice | 899 | 635 | 29.4% | 56.36°C | **61.69°C** | 63.0°C | 3591.3 MHz |
| Exp 3 (30m) | Closed / No Ice | 899 | 478 | 46.8% | 69.74°C | **74.56°C** | 87.0°C | 3589.6 MHz |
| Exp 3 (30m) | Closed / With Ice | 898 | 752 | 16.3% | 48.95°C | **51.86°C** | 54.0°C | 3591.4 MHz |

- **냉각 효과**: 모든 회차에서 `Closed / With Ice`는 `Closed / No Ice` 대비 정제 평균 온도를 **11.6°C → 13.4°C → 22.7°C** 낮췄고, 개방 자연대류(`Open / No Ice`)보다도 **2.9°C ~ 9.8°C** 낮았다.
- **열 안정성**: 30분 부하(Exp 3)에서 `Closed / No Ice`는 클럭 저하·이상치 비율이 **46.8%**까지 치솟았지만, `Closed / With Ice`는 **16.3%**에 그치며 최고 온도도 54.0°C에서 안정됐다.

| Experiment 1 (10–15분) | Experiment 3 (30분) |
| :---: | :---: |
| ![Exp 1 시계열](outputs/figures/exp1_cleaned_timeseries.png) | ![Exp 3 시계열](outputs/figures/exp3_30min_cleaned_timeseries.png) |

---

## 직접 확인하기

`data/raw/`에 실측 HWiNFO CSV 9개를 모두 포함했다. 아래 명령으로 요약표와 그래프 4종을 처음부터 다시 생성할 수 있다.

```bash
pip install -r requirements.txt
python scripts/analyze_cooling.py
python -m unittest discover -s tests -v
```

## 해석 시 한계

- 실제 LNG 극저온 설비가 아니라 **밀폐 챔버 + 얼음(냉열원 모사) + 단일 PC 풀로드** 축소 모형 실험이다.
- 회차(Exp 1~3) 간 실내 외기 온도·얼음 배치 차이가 절대 온도에 영향을 줄 수 있으므로, 회차 간 절대값 비교보다 **동일 회차 내 세 조건 간 상대 온도 차($\Delta T$)**로 해석해야 한다.
- `3,000 MHz` 클럭 기준은 해당 테스트 CPU의 정격 부스트 클럭(~3,590 MHz)에 맞춘 도메인 임계값이다.
