"""NumPy 2.4.6 AVX512 math source identities used by the native opening kernels."""

SVML_REVISION = '3a713b13018325451c1b939d3914ceff5ec68e19'

SVML_FILES = {
    'LICENSE': 'c17011467b4fe6e20fbfbeda4df09e58c2bca5480a063e55735a4000a379aad9',
    'linux/avx512/svml_z0_exp_d_ha.s': 'fd6538e25d5f689e34e35b136d3bda0d09b78142e468e15e6b895a889f5b0b60',
    'linux/avx512/svml_z0_pow_d_ha.s': '24282a2d15f708249486a519a47e11a8d2696c14c6437115b0613e21cbf71e01',
}

SVML_LOG = {'linux/avx512/svml_z0_log_d_ha.s': '24708becd6d7676ddc33c4030ed8a3bed86f82614a4eaf017f74017b3a3cc995'}
SVML_EXPM1 = {
    'linux/avx512/svml_z0_expm1_d_ha.s': 'fbe1d10456ca98fd600203802c6eda843baf1d488bccb51378f8eb96399f06f3',
}
