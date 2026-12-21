#!/usr/bin/env bash
# Renders the D2 diagrams in docs/diagrams/src with the pinned D2 Docker image (no local install needed).
#   docs/diagrams/platform.svg           current platform (src/platform.d2)
#   docs/diagrams/evolution/<module>.svg platform after each module (src/evolution_<module>.d2)
#   docs/diagrams/evolution.gif          the modules as an animation (needs Pillow: pip install pillow)
set -euo pipefail

cd "$(dirname "$0")/.."

D2_IMAGE="${D2_IMAGE:-terrastruct/d2:v0.10.1}"
MODULES=(m1 m2 m3 m3_5 m4 m5 m6 m7 m8 m9 m10 m11 m12)
FRAMES=docs/diagrams/_frames

docker_args=(run --rm)
case "$(uname -s)" in
  MINGW* | MSYS* | CYGWIN*)
    export MSYS_NO_PATHCONV=1
    docker_args+=(-v "$(pwd -W):/home/debian/src")
    ;;
  *)
    docker_args+=(-u "$(id -u):$(id -g)" -v "$PWD:/home/debian/src")
    ;;
esac

d2() {
  docker "${docker_args[@]}" "$D2_IMAGE" --layout elk --theme 0 --pad 40 "$@"
}

mkdir -p docs/diagrams/evolution "$FRAMES"
d2 docs/diagrams/src/platform.d2 docs/diagrams/platform.svg
for module in "${MODULES[@]}"; do
  d2 "docs/diagrams/src/evolution_${module}.d2" "docs/diagrams/evolution/${module}.svg"
done

if python -c "import PIL" 2>/dev/null; then
  for module in "${MODULES[@]}"; do
    d2 "docs/diagrams/src/evolution_${module}.d2" "$FRAMES/${module}.png"
  done
  frames=()
  for module in "${MODULES[@]}"; do frames+=("$FRAMES/${module}.png"); done
  python scripts/diagram_animation.py docs/diagrams/evolution.gif "${frames[@]}"
else
  echo "Pillow is not installed: skipped docs/diagrams/evolution.gif (pip install pillow)." >&2
fi
rm -rf "$FRAMES"
