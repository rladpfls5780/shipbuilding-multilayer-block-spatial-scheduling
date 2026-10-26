#!/usr/bin/env python3
"""공정성 실험 D 표본·빌드 정본 manifest (runner와 analyzer가 공유).

이 파일이 기대 표본과 기대 빌드의 유일한 정의다. 분석기는 실행에 쓰인
폴더를 다시 읽지 않고 이 manifest만 기준으로 완결성을 판정한다.
SHA-256은 배포 시점의 벤치마크 zip과 원본 train 폴더에서 계산한
값이다 (prob_* 포함 - 표본 정체성 완전 고정)."""

EXPECTED_SOLVER_MD5 = "f1f9ff791df9ddbbd2c8f4934d6b431e"   # YR_16/solver.py
EXPECTED_CHECKER_MD5 = "d38be094b28a1014ed5e6999d6a7f01a"  # BEST/utils.py

# 결합 빌드 SHA-256: solver.py + myalgorithm.py + utils.py 세 파일을
# 고정 순서(파일명 포함)로 이어 해시한 값. 엔진 정체성의 정본.
ENGINE_FILES = ('solver.py', 'myalgorithm.py', 'utils.py')
EXPECTED_ENGINE_SHA = ("1b5552a437e410e6630e5edd25ab00b1"
                       "412fcc3b31c16dce1da83004e07a58c6")   # YR_16
EXPECTED_CHECKER_SHA = ("564ff61d6d7a652606fad8bec2aebfcf"
                        "d35cc51b64d0c6abb747c2af9dc4e69f")  # BEST

# 시드 규약: d1ext는 기존 확장 40 주효과(20시드)와의 matched-seed 비교를
# 위해 20시드가 기본이다. d1은 10시드, d2는 5시드.
SEEDS_D1EXT, SEEDS_D1, SEEDS_D2 = 20, 10, 5

EXT40 = [
    'X_d4_oH_r35_s1', 'X_d4_oH_r35_s2',
    'X_d4_oH_r35_s3', 'X_d4_oH_r35_s4',
    'X_d4_oH_r35_s5', 'X_d4_oH_r50_s1',
    'X_d4_oH_r50_s2', 'X_d4_oH_r50_s3',
    'X_d4_oH_r50_s4', 'X_d4_oH_r50_s5',
    'X_d4_oM_r35_s1', 'X_d4_oM_r35_s2',
    'X_d4_oM_r35_s3', 'X_d4_oM_r35_s4',
    'X_d4_oM_r35_s5', 'X_d4_oM_r50_s1',
    'X_d4_oM_r50_s2', 'X_d4_oM_r50_s3',
    'X_d4_oM_r50_s4', 'X_d4_oM_r50_s5',
    'X_d6_oH_r35_s1', 'X_d6_oH_r35_s2',
    'X_d6_oH_r35_s3', 'X_d6_oH_r35_s4',
    'X_d6_oH_r35_s5', 'X_d6_oH_r50_s1',
    'X_d6_oH_r50_s2', 'X_d6_oH_r50_s3',
    'X_d6_oH_r50_s4', 'X_d6_oH_r50_s5',
    'X_d6_oM_r35_s1', 'X_d6_oM_r35_s2',
    'X_d6_oM_r35_s3', 'X_d6_oM_r35_s4',
    'X_d6_oM_r35_s5', 'X_d6_oM_r50_s1',
    'X_d6_oM_r50_s2', 'X_d6_oM_r50_s3',
    'X_d6_oM_r50_s4', 'X_d6_oM_r50_s5',
]

EXT8 = ['X_d4_oH_r35_s1', 'X_d4_oH_r50_s1', 'X_d4_oM_r35_s1', 'X_d4_oM_r50_s1',
        'X_d6_oH_r35_s1', 'X_d6_oH_r50_s1', 'X_d6_oM_r35_s1', 'X_d6_oM_r50_s1']
PROB4 = ['prob_26', 'prob_32', 'prob_38', 'prob_12']
SHAL4 = [('calib', 'C_L_n100_s1'), ('calib', 'C_L_n150_s1'),
         ('scale', 'S_n100_s1'), ('scale', 'S_n500_s1')]
D1_16 = EXT8 + PROB4 + [n for _, n in SHAL4]

# 층별 분리 (사전 층화 분석용)
EXT4L = [n for n in EXT40 if '_d4_' in n]    # 20개
EXT6L = [n for n in EXT40 if '_d6_' in n]    # 20개
# strict-60에서 가장 불안정했던 8개 = 유효 쌍 전무 7개 + 부분 완주 1개.
# strict-180 단계적 실행의 1단계 대상 (완결성 확인 후 나머지 32개 진행).
STAGE8 = ['X_d6_oH_r35_s2', 'X_d6_oH_r35_s3', 'X_d6_oH_r50_s4',
          'X_d6_oM_r50_s1', 'X_d6_oM_r50_s2', 'X_d6_oM_r50_s3',
          'X_d6_oM_r50_s4', 'X_d6_oM_r50_s5']

INSTANCE_SHA = {
    'C_L_n100_s1': '7d2e825c5de71d014e439adf009b44e5407faa9b06da50822b253d82b11a78b7',
    'C_L_n150_s1': '7b7b2a941ee55272a7a3de244e2d1c2dc2003b959dcc585dd93f87fea9dc9c4d',
    'S_n100_s1': '6a063c8257344a3a0d46dccfe4872ea995e9f02095b6f06f99b620075338ec8d',
    'S_n500_s1': '88ac77f78d232e84967e5e4693d89944a82c3923f7f9aab07e668eee08a11259',
    'X_d4_oH_r35_s1': 'a66dfa7514cdf09e867730169f9f4f344e62368659210263d4635687459438ae',
    'X_d4_oH_r35_s2': '738795bb61323dc21bf9b0d9d152a5cf329257c7291f4db4e29591d117a1f676',
    'X_d4_oH_r35_s3': '33dd0ffddf42138fca50e29c1eb166141d607048ae66b83b8c25674a1db08d19',
    'X_d4_oH_r35_s4': '091af2f766f4c05792e7420e74924fc4a006bf5561ff4b9406b6ffa99cc907d6',
    'X_d4_oH_r35_s5': '6cf12aa7dc8834af6856c52993bbb1ca2a51a01aade6b64587eb5ae8df3db60d',
    'X_d4_oH_r50_s1': 'c627382539f433204118a73d995b778ef5f5e1ff312e7ac3542e291195c8d797',
    'X_d4_oH_r50_s2': '476e7cba3a03804bc5f08747241d51a628f85e9769d407c872fde76accac50fd',
    'X_d4_oH_r50_s3': 'f834cb0762effcb01ec9142eb98117988dc1969aee9bdb59bf32155cb9abd46b',
    'X_d4_oH_r50_s4': 'fb0af5d268bc2d4ec245e48371c5f845796e81209cf72dcb1ea9ecbbca3ed516',
    'X_d4_oH_r50_s5': 'c0bb6c67c3fb7e60c026c3c426c3e8e50287bda89f3168709bde35e118c24d35',
    'X_d4_oM_r35_s1': '45affe2bfb5f61b551b5676a672f0535da7c3acd2f65fe9079e373fd8f1318a2',
    'X_d4_oM_r35_s2': 'b4c15fa59532d540fbf178ae56ef47fd5a99e6aa934d249c9534f88d4af1a040',
    'X_d4_oM_r35_s3': 'dbb6410fedf6b9bc69d831077fe9669cf142fa47805c89b531d6976e09d057b4',
    'X_d4_oM_r35_s4': '8a28aa7506f40bb91ccb783d4e3b6c6e9c179d43a168f50bf4dee7544fc46193',
    'X_d4_oM_r35_s5': 'f25686b4b0f46d9f3ad06d8f336af04cc325e382c6c9f39802c69438abf05476',
    'X_d4_oM_r50_s1': '39574e801a76ce3419ba38d88e886577359b924b8791875c91497167eae18703',
    'X_d4_oM_r50_s2': 'e22c2b4c1256b84c0cdf541e883ea4fd3eefc59a00877300a61a65c4aaf74cee',
    'X_d4_oM_r50_s3': 'f5e922ab54efc05bb8ef705a55cb7fbfcad9d70980fee99c0237c1f6f156ffd0',
    'X_d4_oM_r50_s4': '7ec22c2a0d94fbe4384cb45df1d55836f280d411bf7e96639d360a81dec8cf15',
    'X_d4_oM_r50_s5': '0609690f451bcde737e1d197989a589730da713acb3dc000aa5fe1e6fcd2a477',
    'X_d6_oH_r35_s1': '37c6aa7e025bc025ac14567825c3ee6b2abcf8011320c69c24412013f2133cf2',
    'X_d6_oH_r35_s2': '1e184dba6df442ec619cdcd65c1748d5f89725b029e5545d58bd63192ae50c7c',
    'X_d6_oH_r35_s3': '7d3beb0a1e17229e5d3d06ffe4648274c3a503e8ad8386bccdd941f04a31f215',
    'X_d6_oH_r35_s4': '746e2ed3ed72b97f031d6a8a1520e9a8022b580ef9a73faa483318f731d92f00',
    'X_d6_oH_r35_s5': '1e683693188a2b47fb4e080a639496cfe55684f2c54ff3ae38bd3c40daca89c9',
    'X_d6_oH_r50_s1': 'ea0cecae4baa3eed2153541b7caf6f8aae06ecd81ff275d98d07d320eff63e0f',
    'X_d6_oH_r50_s2': 'fb00c299ede07dae024d2b0811d10355caf2818e0646c60e87bbc087524a5a1c',
    'X_d6_oH_r50_s3': 'e7007175c091ed4ba1663543997716281223a4997bb147c1f6fdd4052832ddf0',
    'X_d6_oH_r50_s4': '2926c5d301444c6df51ed9d0341ec4d3513f84e55f00f0143ed643e87f15088c',
    'X_d6_oH_r50_s5': '99e7d624444158f1b0f997e352a5166df27a91051978a17438d3ef941c836aad',
    'X_d6_oM_r35_s1': '6e355cbf1332be571a2a35fb887a48a9e1e62feb26e93ba8fe5834d8964c378b',
    'X_d6_oM_r35_s2': 'da2ec36857a0980110f12ba90d9351a12462e967204c482a41507ccf35e3d888',
    'X_d6_oM_r35_s3': 'df74eaf91ec7297aa96ec81d48b56989572e920a20e85b258ac020c160ea7871',
    'X_d6_oM_r35_s4': 'd3175459639e97938e4aeffb6269ce46608ac42d0d97e0e21bb86d041981a3d3',
    'X_d6_oM_r35_s5': '8338c014e6f7c3cae3d7d4c294e5ace0d7fe94f68d4db377e4abed2ca74cbb0b',
    'X_d6_oM_r50_s1': '8b1a103935b14ee46f5c252a50b118c4c4db64e0251a0eac7e09385aa5dbb7d2',
    'X_d6_oM_r50_s2': 'e2a604a59871f152ed25cb290c8424dd1c8567e734dcde2f99d4299ee22ff712',
    'X_d6_oM_r50_s3': 'bd8b5ac8ba4914281f7f1e93f943dae365556a1d40d61e1a44a08c93cdc9c1bb',
    'X_d6_oM_r50_s4': '087fc063e7a3e17db612aeeaf65d21116743f75633fed599c529b3a1c8aaedd8',
    'X_d6_oM_r50_s5': '0072f245d92ba7ef0c8c03a33463a8ea8426bf649ad4bf3088deb632f54d864d',
    'prob_12': '25a48e10df48262b2b03c8a70c906114fdd496ce6820d4b5ffd2d96e2c539f35',
    'prob_26': '8eec21f19c23dc5ff463ee4b929a2061f03b6a4373926916e3c9cdda15050060',
    'prob_32': '34d916d766ca3ba861961b0eadd56b6d506353ba4e1674023932c9daa28badfd',
    'prob_38': 'e7f9accc8a0f20da377455d0ff38d599ce922c18416c95ccccb0c020aa7e8722',
}
