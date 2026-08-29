# Third-party notices

이 저장소는 아래 자산·명세를 사용하거나 참고했습니다.

## 번들된 폰트

### Pretendard
- 출처: https://github.com/orioncactus/pretendard
- 파일: `static/fonts/Pretendard-{Regular,SemiBold,Bold}.woff2`
- 라이선스: SIL Open Font License 1.1 (`static/fonts/PRETENDARD-LICENSE.txt`)

## 디자인 명세 참고 (코드 미포함)

아래 프로젝트의 **디자인 스펙**(토큰 명명 규약, 타입·간격·그림자 스케일, 컴포넌트
치수 관례)을 참고해 `assets/theme.css`와 `.streamlit/config.toml`을 작성했습니다.
컴포넌트 코드나 에셋을 복사하지 않았으며, 값은 이 프로젝트에 맞게 조정했습니다.

- **shadcn/ui** — https://github.com/shadcn-ui/ui (MIT, Copyright (c) 2023 shadcn)
  참고 항목: surface/foreground 토큰 페어링, 비례식 radius 스케일,
  hover 시 알파 감쇠 규약, 그림자를 최소화하고 1px 헤어라인으로 고도를 표현하는 방식.
- **Untitled UI React** — https://github.com/untitleduico/react (MIT, Copyright (c) 2025 Untitled UI)
  참고 항목: 4단계 텍스트/배경 위계, 타입 스케일(12/14/16/18/20 → 24/30/36),
  다층 그림자 스케일, 배지의 배경/텍스트/링 3중주, `ring-inset` 방식 테두리.
  ※ Untitled UI의 Figma 킷과 React PRO는 별도 유료 라이선스이며 사용하지 않았습니다.
- **Magic UI** — https://github.com/magicuidesign/magicui (MIT)
  참고 항목: conic-gradient + `mask-composite` 링 기법(HIGH 시그널 카드의 border beam),
  진입 스태거와 스켈레톤의 keyframe 구성.

## 데이터 시각화 팔레트

차트 색상은 Okabe-Ito 색각 이상 안전 팔레트를 기반으로 하되, 흰 배경에서 대비가
부족한 노랑을 제외하고 조정했습니다.
