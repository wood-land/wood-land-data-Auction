# -*- coding: utf-8 -*-
"""테스트 파일을 하나씩 돌려도 gosi/ 의 모듈(core 등)을 찾게 한다."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
