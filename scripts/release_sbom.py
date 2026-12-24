#!/usr/bin/env python3
"""Generate offline CycloneDX inventories for the three verified native downloads."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
import tarfile
from urllib.parse import quote

from release_version import release_version

ROOT = Path(__file__).resolve().parents[1]
CPU = {'linux-amd64': 'x86_64', 'linux-arm64': 'aarch64', 'macos-arm64': 'arm64'}
BOOKWORM = 'debian:12'
WOLFI = 'wolfi:20230201'
# Only packages that supply the shipped files belong here. Keep the previous
# distribution's mapping to verify its signed inventories without rewriting them.
RUNTIME_SOURCES = {
    BOOKWORM: {'libc6': 'glibc', 'libgcc-s1': 'gcc-12', 'libstdc++6': 'gcc-12',
               'gcc-12-base': 'gcc-12', 'ca-certificates': 'ca-certificates'},
    WOLFI: {'glibc-2.44': 'glibc-2.44', 'glibc-2.44-locale-posix': 'glibc-2.44', 'ld-linux-2.44': 'glibc-2.44',
            'libgcc': 'gcc', 'libstdc++': 'gcc', 'ca-certificates': 'ca-certificates',
            'ca-certificates-bundle': 'ca-certificates', 'wolfi-baselayout': 'wolfi-baselayout'},
}


def properties(**values):
    return [{'name': f'curlimp:{name}', 'value': value} for name, value in values.items()]


def hashes(digest):
    return [{'alg': 'SHA-256', 'content': digest}]


def component(ref, name, version, kind='library', **details):
    return {'bom-ref': ref, 'type': kind, 'name': name, 'version': version, **details}


def native_sources(build, inputs, platform):
    """Bind the archive's native provenance to the pinned checkout before using it."""
    lock = dict(re.findall(r'^(\w+)=(.+)$', (ROOT / 'engine.lock').read_text(), re.M))
    expected = dict(build_kind='source', engine_source='vendored', engine_version=lock['ENGINE_VERSION'],
                    engine_revision=lock['ENGINE_REVISION'], engine_vendor_sha256=lock['ENGINE_VENDOR_SHA256'],
                    architecture=CPU[platform])
    if platform.startswith('linux-'):
        expected.update(libidn2_version=lock['LIBIDN2_VERSION'], libidn2_source_sha256=lock['LIBIDN2_SOURCE_SHA256'])
    else:
        expected.update(platform='macos', idn_backend='AppleIDN')
    for key, value in expected.items():
        if re.findall(rf'^{key}=(.*)$', build, re.M) != [value]:
            raise ValueError(f'{platform}: invalid engine field {key}')

    if hashlib.sha256(inputs).hexdigest() != lock['ENGINE_VENDOR_SHA256']:
        raise ValueError('Invalid engine input manifest')
    manifest = inputs.decode()
    recipe = (ROOT / 'vendor/engine/CMakeLists.txt').read_bytes()
    if f'{hashlib.sha256(recipe).hexdigest()}  CMakeLists.txt' not in manifest.splitlines():
        raise ValueError('Engine recipe differs from the verified manifest')
    settings = r'^set\((\w+)_(VERSION|COMMIT|URL_HASH) "([^"]+)"\)$'
    pins = re.findall(settings, build, re.M)
    patches = r'^([a-f0-9]{64})  patches/(\w+)\.patch$'
    if pins != re.findall(settings, recipe.decode(), re.M) or \
            sorted(re.findall(patches, build, re.M)) != sorted(re.findall(patches, manifest, re.M)):
        raise ValueError('Native sources or patches differ from the verified inputs')

    versions = {key.lower(): value for key, kind, value in pins if kind != 'URL_HASH'}
    sources = {key.lower(): value.removeprefix('SHA256=') for key, kind, value in pins if kind == 'URL_HASH'}
    patch_hashes = {name: digest for digest, name in re.findall(patches, manifest, re.M)}
    if 'libidn2_version' in expected:
        versions['libidn2'] = expected['libidn2_version']
        sources['libidn2'] = expected['libidn2_source_sha256']
    if sources.keys() != versions.keys() or not patch_hashes.keys() <= sources.keys() or \
            not all(re.fullmatch('[a-f0-9]{64}', value) for value in sources.values()):
        raise ValueError('Incomplete native source inventory')

    libraries = []
    for key, version in sorted(versions.items()):
        # A source archive digest must not be presented as the hash of a patched binary.
        evidence = properties(source_archive_sha256=sources[key])
        if key in patch_hashes:
            evidence.extend(properties(patch_sha256=patch_hashes[key]))
        if key == 'curl':
            version = version.removeprefix('curl-').replace('_', '.')
        name = 'c-ares' if key == 'cares' else key
        libraries.append(component(f'native:{key}', name, version, properties=evidence,
                                   purl=f'pkg:generic/{name}@{quote(version, safe="")}'))
    return expected, libraries


def wolfi_packages(text, arch):
    sources = RUNTIME_SOURCES[WOLFI]
    cpu = CPU[f'linux-{arch}']
    distro = WOLFI.replace(':', '-')
    packages, versions = {}, {}
    for line in text.splitlines():
        fields = line.split()
        if len(fields) != 3:
            raise ValueError('Expected Wolfi package, version and origin')
        name, version, origin = fields
        if name in packages or sources.get(name) != origin or not re.fullmatch(r'[0-9]+(?:\.[0-9]+)*-r[0-9]+', version):
            raise ValueError('Invalid Wolfi runtime package inventory')
        if versions.setdefault(origin, version) != version:
            raise ValueError(f'Inconsistent Wolfi versions for {origin}')
        if origin == 'glibc-2.44' and not version.startswith('2.44-r'):
            raise ValueError('Unexpected Wolfi glibc version')
        qualifiers = f'arch={cpu}&distro={distro}'
        if origin != name:
            qualifiers += f'&upstream={origin}'
        purl = f'pkg:apk/wolfi/{quote(name)}@{version}?{qualifiers}'
        kind = 'file' if origin in ('ca-certificates', 'wolfi-baselayout') or name.endswith('-locale-posix') else 'library'
        packages[name] = component(f'apk:{name}', name, version, purl=purl, kind=kind)
    if packages.keys() != sources.keys():
        raise ValueError('Incomplete Wolfi runtime package inventory')
    return list(packages.values())


def runtime_packages(text, arch, distro):
    if arch not in ('amd64', 'arm64'):
        raise ValueError('Unknown Linux package architecture')
    if distro == WOLFI:
        return wolfi_packages(text, arch)
    if distro != BOOKWORM:
        raise ValueError('Unknown runtime distribution')
    packages = {}
    for line in text.splitlines():
        package, version = line.split()
        name = package.partition(':')[0]
        # dpkg-query can omit architecture suffixes. Only CA data is architecture-independent here.
        expected = 'all' if name == 'ca-certificates' else arch
        if not re.fullmatch('[a-z0-9][a-z0-9.+-]+', name) or name in packages or package not in (name, f'{name}:{expected}'):
            raise ValueError('Invalid Debian runtime package inventory')
        purl = f'pkg:deb/debian/{quote(name)}@{quote(version, safe="")}?arch={expected}'
        packages[name] = component(f'deb:{name}', name, version, purl=purl,
                                   kind='file' if name == 'ca-certificates' else 'library')
    if packages.keys() != RUNTIME_SOURCES[BOOKWORM].keys():
        raise ValueError('Incomplete Debian runtime package inventory')
    return list(packages.values())


def document(archive, digest, version, platform, revision, distro=WOLFI):
    system, arch = platform.split('-')
    linux = system == 'linux'
    prefix = 'runtime/opt/native' if linux else 'provenance'
    name = archive.name.removesuffix('.tar.gz')
    with tarfile.open(archive, 'r:gz') as tar:
        def member(path, limit=65536):
            matches = [m for m in tar if m.name == f'{name}/{path}']
            if len(matches) != 1 or not matches[0].isfile() or not 0 < matches[0].size <= limit:
                raise ValueError(f'Expected one regular file for {platform}/{path}')
            return tar.extractfile(matches[0])

        metadata = json.load(member('release.json'))
        expected = dict(version=version, system=system, architecture=arch, source_revision=revision)
        if not isinstance(metadata, dict) or not expected.items() <= metadata.items():
            raise ValueError(f'Invalid release metadata for {platform}')
        build = member(f'{prefix}/engine-build.txt').read().decode()
        inputs = member(f'{prefix}/engine-inputs.sha256').read()
        engine, libraries = native_sources(build, inputs, platform)
        packages = runtime_packages(member(f'{prefix}/runtime-packages.txt').read().decode(), arch, distro) if linux else []

        def file_hash(path):
            return hashlib.file_digest(member(path, 128 * 1024 * 1024), 'sha256').hexdigest()

        cli_sha = file_hash('runtime/usr/local/bin/curlimp' if linux else 'curlimp')
        libdir = 'runtime/opt/native/lib' if linux else 'lib'
        pattern = r'libcurl-impersonate\.so(?:\.\d+)*' if linux else r'libcurl-impersonate(?:\.\d+)*\.dylib'
        library, = [m.name.removeprefix(name + '/') for m in tar if m.isfile()
                    and re.fullmatch(re.escape(f'{name}/{libdir}/') + pattern, m.name)]
        engine_sha = file_hash(library)

    app = component('bundle', 'curlimp', version, kind='application', hashes=hashes(digest),
                    properties=properties(archive=archive.name, platform=platform, revision=revision,
                                          executable_sha256=cli_sha),
                    description='Native download with recorded engine inputs and bundled runtime package sources. '
                                'Excludes build tools, host libraries and a full transitive dependency audit.')
    native = component('engine', 'libcurl-impersonate', engine['engine_version'], hashes=hashes(engine_sha),
                       properties=properties(path=library, baseline_revision=engine['engine_revision'],
                                             vendor_manifest_sha256=engine['engine_vendor_sha256'],
                                             idn_backend='libidn2' if linux else engine['idn_backend']))
    return {
        'bomFormat': 'CycloneDX', 'specVersion': '1.6', 'version': 1,
        'metadata': {'component': app},
        'components': [native, *libraries, *packages],
        'dependencies': [
            {'ref': 'bundle', 'dependsOn': ['engine', *(p['bom-ref'] for p in packages)]},
            {'ref': 'engine', 'dependsOn': [lib['bom-ref'] for lib in libraries]},
        ],
        'compositions': [{'aggregate': 'incomplete', 'assemblies': ['bundle']}],
    }


def generate(directory, revision):
    version = release_version()
    if not re.fullmatch('[0-9a-f]{40}', revision):
        raise ValueError('Invalid source revision')
    checksums = []
    archives = {}
    for platform in CPU:
        name = f'curlimp-{version}-{platform}'
        archive = directory / f'{name}.tar.gz'
        output = directory / f'{name}.cdx.json'
        if output.exists() or output.is_symlink():
            raise ValueError(f'Refusing to overwrite {output}')
        if archive.is_symlink() or not archive.is_file():
            raise ValueError(f'Missing regular bundle for {platform}')
        with archive.open('rb') as source:
            digest = hashlib.file_digest(source, 'sha256').hexdigest()
        checksums.append(f'{digest}  {archive.name}')
        archives[output] = (archive, digest, version, platform, revision)
    manifest = directory / 'SHA256SUMS'
    if manifest.is_symlink() or not manifest.is_file() or sorted(manifest.read_text().splitlines()) != sorted(checksums):
        raise ValueError('SHA256SUMS does not match the three archives')
    documents = {path: document(*args) for path, args in archives.items()}
    glibc = {item['version'] for doc in documents.values() for item in doc['components']
             if item['bom-ref'] == 'apk:glibc-2.44'}
    if len(glibc) != 1:
        raise ValueError('Linux bundles must use the same Wolfi glibc revision')
    for path, data in documents.items():
        with path.open('x', encoding='utf-8') as output:
            json.dump(data, output, indent=2, sort_keys=True)
            output.write('\n')
        print(path)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--release-dir', type=Path, required=True)
    parser.add_argument('--revision', required=True)
    args = parser.parse_args()
    try:
        generate(args.release_dir, args.revision)
    except (OSError, ValueError, KeyError, tarfile.TarError) as error:
        sys.exit(f'SBOM generation failed: {error}')
