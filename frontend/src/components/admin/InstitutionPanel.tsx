import { ImageUp, Save } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'

import * as api from '../../api/endpoints'
import { useAdminMutation, useBranding } from '../../hooks/queries'
import { Button } from '../ui/Button'
import { Card, CardBody, CardHeader } from '../ui/Card'
import { Spinner } from '../ui/Feedback'
import { FieldError, Input, Label } from '../ui/Field'

interface Form {
  name: string
  short_name: string
  campus: string
  department: string
  academic_year: string
  website: string
}

export function InstitutionPanel() {
  const { data: brand, isLoading } = useBranding()
  const fileRef = useRef<HTMLInputElement>(null)
  const [form, setForm] = useState<Form>({
    name: '', short_name: '', campus: '', department: '', academic_year: '', website: '',
  })
  const [error, setError] = useState('')

  useEffect(() => {
    if (brand) {
      setForm({
        name: brand.name ?? '',
        short_name: brand.short_name ?? '',
        campus: brand.campus ?? '',
        department: brand.department ?? '',
        academic_year: brand.academic_year ?? '',
        website: brand.website ?? '',
      })
    }
  }, [brand])

  const save = useAdminMutation(api.updateInstitution, 'Institution details saved.')
  const logo = useAdminMutation(api.uploadLogo, 'Logo replaced.')

  if (isLoading || !brand) return <Spinner label="Loading institution" />

  const set = (key: keyof Form, value: string) => setForm((f) => ({ ...f, [key]: value }))

  const submit = () => {
    if (!form.name.trim()) {
      setError('The institution name is required.')
      return
    }
    const website = form.website.trim()
    if (website && !/^https?:\/\/\S+\.\S+/.test(website)) {
      setError('Website must be a full address starting with http:// or https://.')
      return
    }
    setError('')
    save.mutate({
      name: form.name.trim(),
      short_name: form.short_name.trim(),
      campus: form.campus.trim(),
      department: form.department.trim(),
      academic_year: form.academic_year.trim(),
      website,
    })
  }

  return (
    <div className="grid gap-5 lg:grid-cols-[1fr_20rem]">
      <Card>
        <CardHeader
          title="Institution details"
          eyebrow="Shown on sign-in, sidebar and reports"
          description="Changes apply immediately for everyone. They are recorded in the audit log."
        />
        <CardBody className="space-y-4">
          <div>
            <Label htmlFor="in-name">Institution name</Label>
            <Input id="in-name" value={form.name} onChange={(e) => set('name', e.target.value)} />
          </div>
          <div className="grid gap-4 sm:grid-cols-2">
            <div>
              <Label htmlFor="in-short" hint="sidebar and tab title">Short name</Label>
              <Input id="in-short" value={form.short_name} onChange={(e) => set('short_name', e.target.value)} />
            </div>
            <div>
              <Label htmlFor="in-year" hint="default for new exams">Academic year</Label>
              <Input id="in-year" className="font-mono" placeholder="2025-26" value={form.academic_year}
                onChange={(e) => set('academic_year', e.target.value)} />
            </div>
          </div>
          <div>
            <Label htmlFor="in-campus">Campus / address</Label>
            <Input id="in-campus" value={form.campus} onChange={(e) => set('campus', e.target.value)} />
          </div>
          <div>
            <Label htmlFor="in-dept" hint="default for new courses and staff">Department</Label>
            <Input id="in-dept" value={form.department} onChange={(e) => set('department', e.target.value)} />
          </div>
          <div>
            <Label htmlFor="in-web" hint="optional">Website</Label>
            <Input id="in-web" type="url" placeholder="https://www.example.edu" value={form.website}
              onChange={(e) => set('website', e.target.value)} />
          </div>
          <FieldError>{error}</FieldError>
          <Button variant="primary" icon={<Save className="h-4 w-4" />} loading={save.isPending}
            onClick={submit}>
            Save details
          </Button>
        </CardBody>
      </Card>

      <Card>
        <CardHeader title="Logo" eyebrow="PNG, JPG, SVG or WEBP · up to 2 MB" />
        <CardBody className="space-y-4">
          <div className="flex h-40 items-center justify-center rounded-md border border-line bg-paper p-4">
            <img src={brand.logo_url} alt={`${brand.short_name || brand.name} logo`}
              className="max-h-full max-w-full object-contain" />
          </div>
          <input
            ref={fileRef}
            type="file"
            accept=".png,.jpg,.jpeg,.svg,.webp"
            className="hidden"
            onChange={(event) => {
              const file = event.target.files?.[0]
              if (file) logo.mutate(file)
              event.target.value = ''
            }}
          />
          <Button variant="secondary" className="w-full" icon={<ImageUp className="h-4 w-4" />}
            loading={logo.isPending} onClick={() => fileRef.current?.click()}>
            Replace logo
          </Button>
          <p className="text-[12px] leading-relaxed text-ink-500">
            A square image with a transparent background works best in the sidebar badge.
          </p>
        </CardBody>
      </Card>
    </div>
  )
}
