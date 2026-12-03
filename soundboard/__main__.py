"""`python -m soundboard`"""
from soundboard.win import systools

systools.no_current_folder_lookup()

from soundboard.core.app import main  # noqa: E402

main()
