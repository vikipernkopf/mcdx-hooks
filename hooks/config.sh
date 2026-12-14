# Shared configuration for the Mathcad workflow scripts.
# Override any value by exporting it before calling a command.

# Folder where you keep your .mcdx worksheets (default for mcdx convert/watch).
export MATHCAD_WORK_DIR="${MATHCAD_WORK_DIR:-$HOME/Mathcad}"

# MCXD-Converter checkout (mcdx -> YAML/XML).
export MATHCAD_CONVERTER="${MATHCAD_CONVERTER:-$HOME/Apps/MCXD-Converter}"

# Wine prefix + runner used by the Mathcad install.
export MATHCAD_PREFIX="${MATHCAD_PREFIX:-$HOME/Apps/mathcad-12}"
export MATHCAD_WINE="${MATHCAD_WINE:-$HOME/.local/share/lutris/runners/wine/wine-11.0-staging-amd64/bin/wine}"
export MATHCAD_INSTALL_DIR="${MATHCAD_INSTALL_DIR:-$MATHCAD_PREFIX/drive_c/PTC/Mathcad12}"

# Derived folders.
export MATHCAD_XML_DIR="$MATHCAD_WORK_DIR/.xml"
export MATHCAD_PDF_DIR="$MATHCAD_WORK_DIR/.pdf"
